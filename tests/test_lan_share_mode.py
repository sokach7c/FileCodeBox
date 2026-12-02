"""Tests for LAN share mode configuration and public listing endpoint."""
import datetime

import httpx
import pytest

from apps.base.models import FileCodes
from core.utils import get_now
from tests.test_api_contract import _check_contract


async def _login(client: httpx.AsyncClient) -> str:
    from tests.conftest import TEST_ADMIN_PASSWORD

    response = await client.post(
        "/admin/login", json={"password": TEST_ADMIN_PASSWORD}
    )
    assert response.status_code == 200, response.text
    return response.json()["detail"]["token"]


async def _set_lan_share_mode(
    client: httpx.AsyncClient, token: str, enabled: int
) -> None:
    response = await client.patch(
        "/admin/config/update",
        json={"lan_share_mode": enabled},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200, response.text


@pytest.mark.asyncio
class TestLanShareMode:
    async def test_disabled_by_default_and_blocks_listing(self, initialized_client):
        config_resp = await initialized_client.get("/api/v1/config")
        assert config_resp.status_code == 200
        payload = config_resp.json()
        _check_contract(payload, "/api/v1/config")
        assert payload["detail"]["config"]["lan_share_mode"] == 0
        assert payload["detail"]["meta"]["features"]["lan_share_mode"] is False

        list_resp = await initialized_client.get("/share/lan/items")
        assert list_resp.status_code == 403

    async def test_enable_and_list_files_and_texts_with_filters(
        self, initialized_client
    ):
        token = await _login(initialized_client)
        await _set_lan_share_mode(initialized_client, token, 1)

        config_resp = await initialized_client.get("/api/v1/config")
        assert config_resp.status_code == 200
        assert config_resp.json()["detail"]["config"]["lan_share_mode"] == 1
        assert config_resp.json()["detail"]["meta"]["features"]["lan_share_mode"] is True

        # Upload active file
        file_resp = await initialized_client.post(
            "/share/file/",
            data={"expire_value": "1", "expire_style": "day"},
            files={"file": ("report.txt", b"hello lan world", "text/plain")},
        )
        assert file_resp.status_code == 200, file_resp.text
        file_code = file_resp.json()["detail"]["code"]

        # Upload active short text
        short_text_resp = await initialized_client.post(
            "/share/text/",
            data={"text": "LAN quick note", "expire_value": "1", "expire_style": "day"},
        )
        assert short_text_resp.status_code == 200, short_text_resp.text
        short_code = short_text_resp.json()["detail"]["code"]

        # Upload active long text (> 300 chars)
        long_text = "A" * 350
        long_text_resp = await initialized_client.post(
            "/share/text/",
            data={"text": long_text, "expire_value": "1", "expire_style": "forever"},
        )
        assert long_text_resp.status_code == 200, long_text_resp.text
        long_code = long_text_resp.json()["detail"]["code"]

        # Upload count-limited text (must hide preview and not consume usage on list)
        count_text_resp = await initialized_client.post(
            "/share/text/",
            data={
                "text": "secret once text",
                "expire_value": "2",
                "expire_style": "count",
            },
        )
        assert count_text_resp.status_code == 200, count_text_resp.text
        count_code = count_text_resp.json()["detail"]["code"]

        # Seed expired time record & exhausted count record (must be excluded)
        now = await get_now()
        await FileCodes.create(
            code="EXP01",
            prefix="old",
            suffix=".zip",
            uuid_file_name="old.zip",
            file_path="share/data/old",
            size=10,
            expired_at=now - datetime.timedelta(hours=1),
            expired_count=-1,
        )
        await FileCodes.create(
            code="EXP02",
            prefix="Text",
            text="exhausted",
            size=9,
            expired_at=now + datetime.timedelta(hours=1),
            expired_count=0,
        )

        # File tab
        files_resp = await initialized_client.get(
            "/share/lan/items", params={"type": "file", "page": 1, "size": 20}
        )
        assert files_resp.status_code == 200, files_resp.text
        files_payload = files_resp.json()
        _check_contract(files_payload, "/share/lan/items?type=file")
        files_detail = files_payload["detail"]
        assert files_detail["file_count"] == 1
        assert files_detail["text_count"] == 3
        assert files_detail["total"] == 1
        assert len(files_detail["items"]) == 1
        item = files_detail["items"][0]
        assert item["code"] == file_code
        assert item["name"] == "report.txt"
        assert item["type"] == "file"
        assert item["is_text"] is False
        assert "file_path" not in item
        assert "uuid_file_name" not in item

        # Text tab
        texts_resp = await initialized_client.get(
            "/share/lan/items", params={"type": "text", "page": 1, "size": 20}
        )
        assert texts_resp.status_code == 200, texts_resp.text
        texts_payload = texts_resp.json()
        _check_contract(texts_payload, "/share/lan/items?type=text")
        texts_by_code = {i["code"]: i for i in texts_payload["detail"]["items"]}
        assert set(texts_by_code.keys()) == {short_code, long_code, count_code}
        assert texts_by_code[short_code]["text_preview"] == "LAN quick note"
        assert texts_by_code[short_code]["text_truncated"] is False
        assert len(texts_by_code[long_code]["text_preview"]) == 300
        assert texts_by_code[long_code]["text_length"] == 350
        assert texts_by_code[long_code]["text_truncated"] is True
        assert texts_by_code[count_code]["text_preview"] is None
        assert texts_by_code[count_code]["text_truncated"] is True
        assert texts_by_code[count_code]["remaining_downloads"] == 2
        assert texts_by_code[count_code]["used_count"] == 0

        # Keyword filter
        search_resp = await initialized_client.get(
            "/share/lan/items", params={"type": "text", "keyword": "quick"}
        )
        assert search_resp.status_code == 200
        assert [i["code"] for i in search_resp.json()["detail"]["items"]] == [short_code]

        # Invalid type rejected
        bad_type_resp = await initialized_client.get(
            "/share/lan/items", params={"type": "invalid"}
        )
        assert bad_type_resp.status_code == 400

        # Admin can delete using the id returned by LAN list
        delete_resp = await initialized_client.request(
            "DELETE",
            "/admin/file/delete",
            json={"id": item["id"]},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert delete_resp.status_code == 200
        after_delete = await initialized_client.get(
            "/share/lan/items", params={"type": "file"}
        )
        assert after_delete.json()["detail"]["file_count"] == 0
        assert after_delete.json()["detail"]["items"] == []
