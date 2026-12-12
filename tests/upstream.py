"""Run inside the pinned Comet environment with the StremThru SDK installed."""

import asyncio
import os
import sys
import time

from comet.core.models import database
from comet.debrid.stremthru import StremThru as CometStore
from comet.services.debrid_cache import shutdown_cache_writes
from comet.utils.http_client import HttpSession
from RTN import parse
from stremthru import StremThru


async def run():
    key = os.environ["TEST_KEY"]
    server = os.environ["PUBLIC_URL"]
    mid, btih, title, size = sys.argv[1:]
    await database.connect()
    try:
        if sys.argv[0].endswith("upstream.py") and os.getenv("PREPARE"):
            # The only catalog fixture is a generated video. Use Comet's actual RTN parser.
            await database.execute(
                """INSERT INTO media_metadata_cache(media_id,title,year,metadata_updated_at,aliases_updated_at)
                    VALUES(:id,'Teste',2025,:ts,:ts)""",
                {"id": "imdb:" + mid, "ts": time.time()},
            )
            await database.execute(
                """INSERT INTO torrents(media_id,info_hash,title,file_index,seeders,size,tracker,parsed_json,updated_at)
                VALUES(:id,:hash,:name,0,1,:size,'Local',:parsed,:ts)""",
                dict(
                    id=mid,
                    hash=btih,
                    name=title,
                    size=int(size),
                    parsed=parse(title).model_dump_json(),
                    ts=time.time(),
                ),
            )
            return
        sdk = StremThru(server, auth={"store": "hyperdebrid", "token": key}).store
        assert (await sdk.get_user()).data["subscription_status"] == "premium"
        assert (await sdk.add_magnet("magnet:?xt=urn:btih:" + btih)).data["id"] == btih
        assert (await sdk.check_magnet([btih])).data["items"][0]["status"] == "cached"
        assert (await sdk.list_magnets()).data["total_items"] == 1
        file = (await sdk.get_magnet(btih)).data["files"][0]
        assert (
            (await sdk.generate_link(file["link"]))
            .data["link"]
            .startswith(server + "/play/")
        )
        async with HttpSession() as session:
            adapter = CometStore(session, mid, mid, "hyperdebrid:" + key, "127.0.0.1")
            await adapter.check_premium()
            assert (await adapter.get_instant([btih]))["data"]["items"][0]["files"][0][
                "size"
            ] == int(size)
            assert (await adapter.list_magnets())[1] == 1
            url = await adapter.generate_download_link(
                btih, "0", "Teste", title, None, None
            )
            async with session.get(url, headers={"Range": "bytes=0-7"}) as r:
                assert r.status == 206 and (await r.read())[4:] == b"ftyp"
            await shutdown_cache_writes()
        await sdk.remove_magnet(btih)
        assert (await sdk.list_magnets()).data["total_items"] == 0
    finally:
        await database.disconnect()


if __name__ == "__main__":
    asyncio.run(run())
