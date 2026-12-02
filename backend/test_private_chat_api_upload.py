import io
import zipfile



def test_private_chat_upload_endpoint_accepts_text_file(client):
    response = client.post(
        '/api/v1/private-chat/upload',
        headers={'Authorization': f'Bearer {TOKEN}'},
        files={'file': ('chat.txt', b'21/05/19, 10:07 pm - Ami: OYO', 'text/plain')},
    )
    assert response.status_code == 200
    body = response.json()
    assert body['messages_parsed'] == 1
    assert body['file']['filename'] == 'chat.txt'
    assert body['file']['files'][0]['kind'] == 'text'


def test_private_chat_upload_endpoint_inventories_media_in_zip(client):
    import io
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as archive:
        archive.writestr('chat.txt', '21/05/19, 10:07 pm - Ami: OYO')
        archive.writestr('photo.jpg', b'image')
    response = client.post(
        '/api/v1/private-chat/upload',
        headers={'Authorization': f'Bearer {TOKEN}'},
        files={'file': ('chat.zip', buf.getvalue(), 'application/zip')},
    )
    assert response.status_code == 200
    assert response.json()['file']['media_files'] == 1
