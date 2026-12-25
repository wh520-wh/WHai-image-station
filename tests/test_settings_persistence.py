import asyncio
import json

from src.config.database import Database


def test_source_config_update_preserves_existing_api_key_when_left_blank(tmp_path):
    async def scenario():
        db = Database(str(tmp_path / "data.db"))
        await db.connect()
        try:
            source_id = await db.save_source(
                {
                    "id": "src_test",
                    "name": "测试来源",
                    "api_base_url": "https://first.example/v1",
                    "api_key_encrypted": b"encrypted-secret",
                    "custom_headers": json.dumps({"X-First": "1"}),
                    "proxy": "http://127.0.0.1:8080",
                    "is_active": 1,
                }
            )

            await db.save_source(
                {
                    "id": source_id,
                    "name": "测试来源",
                    "api_base_url": "https://second.example/v1",
                    "api_key_encrypted": None,
                    "custom_headers": json.dumps({"X-Second": "2"}),
                    "proxy": None,
                    "is_active": 1,
                }
            )

            source = await db.get_source(source_id)
            assert source is not None
            assert source["api_base_url"] == "https://second.example/v1"
            assert source["api_key_encrypted"] == b"encrypted-secret"
            assert json.loads(source["custom_headers"]) == {"X-Second": "2"}
            assert source["proxy"] is None
        finally:
            await db.close()

    asyncio.run(scenario())
