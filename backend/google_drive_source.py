"""Google Drive v3 change source with bounded text extraction.

The caller supplies a bearer-token provider so credentials and refresh policy
stay outside the indexer. Only Google Docs and plain text files are ingested.
"""
from __future__ import annotations

from io import BytesIO
from typing import Any, Callable
from urllib.parse import quote

import httpx
from pypdf import PdfReader

try:
    from .drive_indexer import DriveChange
except ImportError:
    from drive_indexer import DriveChange


class GoogleDriveSource:
    API = "https://www.googleapis.com/drive/v3"
    DOC_MIME = "application/vnd.google-apps.document"
    PDF_MIME = "application/pdf"
    TEXT_MIMES = {"text/plain", "text/markdown"}

    def __init__(
        self,
        access_token: Callable[[], str],
        *,
        client: httpx.Client | None = None,
        timeout: float = 20.0,
        max_bytes: int = 2_000_000,
    ) -> None:
        self._access_token = access_token
        self._client = client or httpx.Client(timeout=timeout)
        self._owns_client = client is None
        self._max_bytes = max_bytes

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def _request(self, url: str, **kwargs: Any) -> httpx.Response:
        token = self._access_token()
        if not token:
            raise RuntimeError("Google Drive access token is unavailable.")
        response = self._client.get(
            url,
            headers={"Authorization": f"Bearer {token}"},
            **kwargs,
        )
        response.raise_for_status()
        return response

    def _metadata(self, file_id: str) -> dict[str, Any]:
        response = self._request(
            f"{self.API}/files/{quote(file_id, safe='')}",
            params={"fields": "id,name,mimeType,modifiedTime,webViewLink,parents,trashed"},
        )
        return response.json()

    def _extract(self, file_id: str, mime_type: str) -> str:
        if mime_type == self.DOC_MIME:
            response = self._request(
                f"{self.API}/files/{quote(file_id, safe='')}/export",
                params={"mimeType": "text/plain"},
            )
        elif mime_type in self.TEXT_MIMES:
            response = self._request(
                f"{self.API}/files/{quote(file_id, safe='')}",
                params={"alt": "media"},
            )
        elif mime_type == self.PDF_MIME:
            response = self._request(
                f"{self.API}/files/{quote(file_id, safe='')}",
                params={"alt": "media"},
            )
        else:
            raise ValueError(f"Unsupported Google Drive MIME type: {mime_type}")
        if len(response.content) > self._max_bytes:
            raise ValueError(f"Google Drive text export exceeds {_format_bytes(self._max_bytes)}.")
        if mime_type == self.PDF_MIME:
            reader = PdfReader(BytesIO(response.content), strict=True)
            if reader.is_encrypted:
                raise ValueError("Encrypted PDFs are not supported by Drive text extraction.")
            if len(reader.pages) > 250:
                raise ValueError("PDF exceeds the 250-page extraction limit.")
            text = "\n".join(page.extract_text() or "" for page in reader.pages).strip()
            if not text:
                raise ValueError("PDF has no extractable text; scanned PDFs require OCR.")
            return text
        return response.content.decode("utf-8-sig")

    def _change_from_file(self, metadata: dict[str, Any], *, skip_unsupported: bool) -> DriveChange | None:
        file_id = metadata.get("id")
        if not file_id or metadata.get("trashed"):
            return None
        mime_type = metadata.get("mimeType", "")
        if mime_type == "application/vnd.google-apps.folder":
            return None
        uri = metadata.get("webViewLink") or f"https://drive.google.com/open?id={quote(file_id)}"
        supported = mime_type in {self.DOC_MIME, self.PDF_MIME} or mime_type in self.TEXT_MIMES
        if not supported:
            return None if skip_unsupported else DriveChange(file_id, uri, deleted=True)
        name = metadata.get("name", file_id)
        return DriveChange(
            file_id=file_id,
            source_uri=uri,
            content=self._extract(file_id, mime_type),
            metadata={
                "artifact_type": mime_type,
                "source_modified_at": metadata.get("modifiedTime"),
                "drive_path": "/".join([*(metadata.get("parents") or []), name]),
                "claim_class": "OPEN",
                "rights_status": "unreviewed",
            },
        )

    def list_changes(self, sync_token: str | None) -> tuple[list[DriveChange], str]:
        if sync_token is None:
            token_response = self._request(
                f"{self.API}/changes/startPageToken", params={"fields": "startPageToken"}
            )
            sync_token = token_response.json()["startPageToken"]
            changes: list[DriveChange] = []
            page_token: str | None = None
            while True:
                params: dict[str, Any] = {
                    "pageSize": 1000,
                    "q": "trashed = false",
                    "supportsAllDrives": "true",
                    "includeItemsFromAllDrives": "true",
                    "fields": "nextPageToken,files(id,name,mimeType,modifiedTime,webViewLink,parents,trashed)",
                }
                if page_token:
                    params["pageToken"] = page_token
                page = self._request(f"{self.API}/files", params=params).json()
                for metadata in page.get("files", []):
                    change = self._change_from_file(metadata, skip_unsupported=True)
                    if change is not None:
                        changes.append(change)
                page_token = page.get("nextPageToken")
                if not page_token:
                    break
            return changes, sync_token

        changes: list[DriveChange] = []
        page_token = sync_token
        next_start_token: str | None = None
        while page_token:
            response = self._request(
                f"{self.API}/changes",
                params={
                    "pageToken": page_token,
                    "pageSize": 1000,
                    "includeRemoved": "true",
                    "includeItemsFromAllDrives": "true",
                    "supportsAllDrives": "true",
                    "fields": "nextPageToken,newStartPageToken,changes(fileId,removed,file(id,name,mimeType,modifiedTime,webViewLink,parents,trashed))",
                },
            ).json()
            for item in response.get("changes", []):
                file_id = item.get("fileId")
                file_info = item.get("file") or {}
                if not file_id or item.get("removed") or file_info.get("trashed"):
                    if file_id:
                        changes.append(DriveChange(file_id, f"https://drive.google.com/open?id={quote(file_id)}", deleted=True))
                    continue
                metadata = self._metadata(file_id)
                change = self._change_from_file(metadata, skip_unsupported=False)
                if change is not None:
                    changes.append(change)
            page_token = response.get("nextPageToken")
            next_start_token = response.get("newStartPageToken", next_start_token)
        if not next_start_token:
            raise RuntimeError("Google Drive changes response omitted newStartPageToken.")
        return changes, next_start_token


def _format_bytes(value: int) -> str:
    return f"{value / 1_000_000:g} MB"
