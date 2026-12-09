"""KALKI's bounded model lab. Text generation only: no tools, URLs or code execution."""
from __future__ import annotations

import asyncio
import hashlib
import logging
import math
import os
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal, TypedDict
from uuid import UUID

import httpx2 as httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI
from langgraph.graph import END, START, StateGraph
from langsmith import tracing_context
from starlette.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, Field, StrictBool

try:
    from .auth import require_bearer_token
except ImportError:  # legacy test layout
    from auth import require_bearer_token

router = APIRouter(prefix="/api/v1/model-studio", dependencies=[Depends(require_bearer_token)])
Tier = Literal["local", "free", "paid"]
ORDER: tuple[Tier, ...] = ("local", "free", "paid")
MAX_OUTPUT = 256
SYSTEM = "You are KALKI Model Studio. Answer concisely. You have no tools. Do not claim to have performed any external action."
CANARY_SYSTEM = SYSTEM + " Reply in the user's language unless asked otherwise. State uncertainty rather than inventing missing facts."
STABLE_VERSION = "studio-v1"
CANARY_VERSION = "studio-v2"
FREE_URL = "https://openrouter.ai/api/v1"
PAID_URL = "https://api.openai.com/v1"


def positive_int(name: str) -> int:
    try:
        return min(10**9, max(0, int(os.getenv(name, "0"))))
    except ValueError:
        return 0


def loopback_base_url(value: str) -> str | None:
    """Normalize with the same URL parser used for model dispatch."""
    try:
        endpoint = httpx.URL(value)
    except (ValueError, httpx.InvalidURL):
        return None
    if (endpoint.scheme not in {"http", "https"} or endpoint.host not in {"127.0.0.1", "::1"}
            or endpoint.userinfo or endpoint.query or endpoint.fragment):
        return None
    return str(endpoint)


@dataclass(frozen=True)
class Provider:
    tier: Tier
    model: str
    url: str
    key: str


class Run(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    run_id: UUID
    pilot_session_id: UUID | None = None
    prompt: str = Field(min_length=1, max_length=2048)
    mode: Literal["simulate", "live"] = "simulate"
    route: Literal["auto", "local", "free", "paid"] = "auto"
    allow_remote: StrictBool = False
    allow_paid: StrictBool = False
    simulate_unavailable: list[Tier] = Field(default_factory=list, max_length=3)


class TruncatedResponse(ValueError):
    """A cut-off response is not a completed answer."""


class State(TypedDict, total=False):
    run: Run
    order: list[Tier]
    attempts: list[dict]
    answer: str
    selected: Tier | None
    model: str | None
    new_reservation: int
    generation_attempts: int
    prompt_version: str


class Studio:
    def __init__(self, db: str):
        self.db = db
        percent = positive_int("KALKI_PROMPT_CANARY_PERCENT")
        self.canary_percent = percent if percent <= 10 else 0
        with closing(sqlite3.connect(self.db)) as con, con:
            con.execute("CREATE TABLE IF NOT EXISTS model_studio_budget (run_id TEXT PRIMARY KEY, ts INTEGER NOT NULL, ceiling INTEGER NOT NULL)")
            con.execute("CREATE INDEX IF NOT EXISTS model_studio_budget_ts ON model_studio_budget(ts)")
        local = os.getenv("KALKI_LOCAL_MODEL", "").strip()
        free = os.getenv("KALKI_FREE_MODEL", "").strip()
        paid = os.getenv("KALKI_PAID_MODEL", "").strip()
        self.providers: dict[Tier, Provider] = {}
        self.local_endpoint_rejected = False
        if local:
            url = loopback_base_url(os.getenv("KALKI_LOCAL_BASE_URL", "http://127.0.0.1:8001/v1"))
            if url is None:
                self.local_endpoint_rejected = True
            else:
                self.providers["local"] = Provider("local", local, url, os.getenv("KALKI_LOCAL_API_KEY") or "local-not-a-secret")
        if free.endswith(":free") and os.getenv("KALKI_FREE_API_KEY"):
            self.providers["free"] = Provider("free", free, FREE_URL, os.environ["KALKI_FREE_API_KEY"])
        self.budget = (positive_int("KALKI_PAID_RESERVE_USD_MICROS"), positive_int("KALKI_5H_USD_MICROS"), positive_int("KALKI_WEEK_USD_MICROS"))
        if (paid and os.getenv("KALKI_PAID_API_KEY") and os.getenv("KALKI_PAID_ENABLED") == "1"
                and self.budget[0] > 0 and all(cap >= self.budget[0] for cap in self.budget[1:])):
            self.providers["paid"] = Provider("paid", paid, PAID_URL, os.environ["KALKI_PAID_API_KEY"])
        self.telemetry = os.getenv("KALKI_OBSERVABILITY", "").lower()
        self.trace_client = None
        if self.telemetry in ("langsmith", "langfuse"):
            try:
                if self.telemetry == "langsmith" and os.getenv("LANGSMITH_API_KEY"):
                    from langsmith import Client
                    self.trace_client = Client(auto_batch_tracing=False, timeout_ms=1500, omit_traced_runtime_info=True)
                elif self.telemetry == "langfuse" and os.getenv("LANGFUSE_SECRET_KEY") and os.getenv("LANGFUSE_PUBLIC_KEY"):
                    from langfuse import Langfuse
                    from opentelemetry.sdk.trace import TracerProvider
                    self.trace_client = Langfuse(timeout=2, tracer_provider=TracerProvider())
            except Exception:
                logging.getLogger(__name__).warning("Model Studio metadata tracing could not initialize")
        graph = StateGraph(State)
        graph.add_node("plan", self.plan)
        for tier in ORDER:
            async def node(state: State, tier: Tier = tier) -> dict:
                return await self.attempt(tier, state)
            graph.add_node(tier, node)
        graph.add_edge(START, "plan")
        edges = {**{tier: tier for tier in ORDER}, "done": END}
        for source in ("plan", *ORDER):
            graph.add_conditional_edges(source, self.next, edges)
        self.graph = graph.compile()

    def prompt_version(self, session_id: UUID | None) -> str:
        if session_id is None or self.canary_percent == 0:
            return STABLE_VERSION
        digest = hashlib.sha256(b"kalki-studio-v2:" + session_id.bytes).digest()
        bucket = int.from_bytes(digest[:8], "big") % 100
        return CANARY_VERSION if bucket < self.canary_percent else STABLE_VERSION

    def loopback_provider(self) -> bool:
        provider = self.providers.get("local")
        return provider is not None and loopback_base_url(provider.url) is not None

    def plan(self, state: State) -> dict:
        run = state["run"]
        return {"order": list(ORDER) if run.route == "auto" else [run.route], "attempts": [], "selected": None,
                "answer": "", "model": None, "new_reservation": 0, "generation_attempts": 0,
                "prompt_version": self.prompt_version(run.pilot_session_id)}

    @staticmethod
    def next(state: State) -> str:
        n = len(state["attempts"])
        return "done" if state["selected"] or n >= len(state["order"]) else state["order"][n]

    def spent(self, con: sqlite3.Connection, now: float) -> tuple[int, int]:
        return tuple(con.execute(
            "SELECT COALESCE(SUM(CASE WHEN ts > ? THEN ceiling ELSE 0 END), 0), COALESCE(SUM(ceiling), 0) FROM model_studio_budget WHERE ts > ?",
            (now - 18000, now - 604800),
        ).fetchone())

    def reserve(self, run_id: UUID) -> str | None:
        reserve, cap5, cap7 = self.budget
        with closing(sqlite3.connect(self.db, timeout=2)) as con, con:
            con.execute("BEGIN IMMEDIATE")
            now = time.time()
            if con.execute("SELECT 1 FROM model_studio_budget WHERE run_id = ?", (str(run_id),)).fetchone():
                return "duplicate_paid_run"
            spent5, spent7 = self.spent(con, now)
            if spent5 + reserve > cap5 or spent7 + reserve > cap7:
                return "budget_exhausted"
            # No refund after dispatch: a timeout doesn't prove the provider didn't bill.
            con.execute("INSERT INTO model_studio_budget VALUES (?, ?, ?)", (str(run_id), math.ceil(now), reserve))
        return None

    @staticmethod
    def http_client() -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=10.0, trust_env=False, follow_redirects=False)

    async def generate(self, provider: Provider, prompt: str, system: str = SYSTEM) -> str:
        kwargs = {}
        if provider.tier == "free":
            kwargs["extra_body"] = {"provider": {"allow_fallbacks": False}, "max_tokens": MAX_OUTPUT}
        else:
            kwargs["max_tokens"] = MAX_OUTPUT
        async with self.http_client() as client:
            with httpx.Client(timeout=10.0, trust_env=False, follow_redirects=False) as sync_client:
                model = ChatOpenAI(model=provider.model, base_url=provider.url, api_key=provider.key, use_responses_api=False,
                                   max_retries=0, timeout=10, http_async_client=client, http_client=sync_client, **kwargs)
                reply = await model.ainvoke([SystemMessage(content=system), HumanMessage(content=prompt)])
        if reply.response_metadata.get("finish_reason") in {"length", "max_tokens"}:
            raise TruncatedResponse()
        if not isinstance(reply.content, str) or not reply.content.strip():
            raise ValueError("Empty or unsupported model response")
        return reply.content[:12000]

    async def attempt(self, tier: Tier, state: State) -> dict:
        run = state["run"]
        started = time.monotonic()
        model, answer, reserved = None, "", 0
        generation_attempts = state["generation_attempts"]
        if tier != "local" and not run.allow_remote:
            status = "remote_not_allowed"
        elif tier == "paid" and not run.allow_paid:
            status = "paid_not_allowed"
        elif run.mode == "simulate":
            status = "simulated_unavailable" if tier in run.simulate_unavailable else "simulated_success"
            if status == "simulated_success":
                model, answer = f"fixture-{tier}", "This is a simulated answer. No model was called and no budget was used."
        elif tier not in self.providers:
            status = "local_endpoint_rejected" if tier == "local" and self.local_endpoint_rejected else "not_configured"
        else:
            provider = self.providers[tier]
            status = "provider_unavailable"
            model = provider.model
            if tier == "paid":
                try:
                    blocked = self.reserve(run.run_id)
                except sqlite3.Error:
                    blocked = "ledger_unavailable"
                if blocked:
                    return {"attempts": state["attempts"] + [{"tier": tier, "status": blocked, "ms": 0}]}
                reserved = self.budget[0]
            try:
                system = CANARY_SYSTEM if state["prompt_version"] == CANARY_VERSION else SYSTEM
                generation_attempts += 1
                answer = await asyncio.wait_for(self.generate(provider, run.prompt, system), timeout=12)
                status = "answered"
            except TruncatedResponse:
                status = "response_truncated"
            except Exception:
                # Never relay upstream error bodies, credentials, prompts or responses.
                pass
        result = {"attempts": state["attempts"] + [{"tier": tier, "status": status, "ms": int((time.monotonic() - started) * 1000)}],
                  "new_reservation": state["new_reservation"] + reserved,
                  "generation_attempts": generation_attempts}
        if answer:
            result.update(answer=answer, selected=tier, model=model)
        return result

    def trace(self, run: Run, result: dict, started: datetime) -> None:
        if self.trace_client is None or run.mode != "live":
            return
        try:
            metadata = trace_summary(result)
            if self.telemetry == "langsmith":
                self.trace_client.create_run("kalki-model-studio", inputs={}, outputs=metadata,
                                             run_type="chain", start_time=started, end_time=datetime.now(timezone.utc))
            else:
                with self.trace_client.start_as_current_observation(name="kalki-model-studio", metadata=metadata):
                    pass
        except Exception:
            logging.getLogger(__name__).warning("Model Studio metadata trace failed")


TRACE_STATUSES = frozenset({
    "remote_not_allowed", "paid_not_allowed", "local_endpoint_rejected",
    "not_configured", "provider_unavailable", "duplicate_paid_run",
    "budget_exhausted", "answered", "response_truncated",
})


def trace_summary(result: dict) -> dict:
    """Export only known routing metadata, not the mutable internal result."""
    selected = result.get("selected")
    summary: dict = {"selected": selected if type(selected) is str and selected in ORDER else "none",
                     "attempts": []}
    seen = set()
    for attempt in result.get("attempts", []):
        tier = attempt.get("tier")
        if type(tier) is not str or tier not in ORDER or tier in seen:
            continue
        seen.add(tier)
        status = attempt.get("status")
        row: dict = {"tier": tier, "status": status if type(status) is str and status in TRACE_STATUSES else "unknown"}
        ms = attempt.get("ms")
        if type(ms) is int and 0 <= ms < 2**31:
            row["ms"] = ms
        summary["attempts"].append(row)
    reservation = result.get("new_reservation")
    if type(reservation) is int and 0 <= reservation <= 10**9:
        summary["reservation_usd_micros"] = reservation
    return summary


@router.get("/status")
def status(request: Request, response: Response) -> dict:
    response.headers["Cache-Control"] = "no-store"
    studio: Studio = request.app.state.model_studio
    with closing(sqlite3.connect(studio.db)) as con:
        spent5, spent7 = studio.spent(con, time.time())
    return {"providers": {tier: studio.providers[tier].model if tier in studio.providers else None for tier in ORDER},
            "reserved_5h": spent5, "reserved_7d": spent7,
            "limit_5h": studio.budget[1], "limit_7d": studio.budget[2],
            "observability": studio.telemetry if studio.trace_client else "off",
            "prompt_canary_percent": studio.canary_percent}


@router.post("/run")
async def execute(run: Run, request: Request, response: Response) -> dict:
    response.headers["Cache-Control"] = "no-store"
    if run.mode == "live" and run.simulate_unavailable:
        raise HTTPException(422, "Simulated outages are only available in simulation mode.")
    studio: Studio = request.app.state.model_studio
    if run.pilot_session_id is not None:
        if run.route != "local" or run.allow_remote or run.allow_paid:
            raise HTTPException(422, "Prompt pilot requires the local route without hosted consent.")
        if run.mode == "live" and not studio.loopback_provider():
            raise HTTPException(422, "Live prompt pilot requires a configured loopback model.")
    # Ambient LANGSMITH_TRACING must never export raw graph state or LLM payloads.
    started = datetime.now(timezone.utc)
    with tracing_context(enabled=False):
        result = await studio.graph.ainvoke({"run": run}, config={"recursion_limit": 8})
    if studio.trace_client is not None and run.mode == "live" and run.pilot_session_id is None:
        await run_in_threadpool(studio.trace, run, result, started)
    return {"run_id": str(run.run_id), "mode": run.mode, "selected": result["selected"],
            "model": result["model"], "prompt_version": result["prompt_version"], "answer": result["answer"], "attempts": result["attempts"],
            "answer_verification": "not_performed",
            "routing_metrics": {"tiers_checked": len(result["attempts"]),
                                "generation_attempts": result["generation_attempts"]},
            "reserved_usd_micros": result["new_reservation"]}
