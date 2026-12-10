import os
import time
from io import BytesIO
from PIL import Image
from httpx import AsyncClient, ASGITransport
from alcor_api.main import create_app
from alcor_api.legacy_asset_directory import _VERIFIED_CACHE
import pytest

@pytest.mark.asyncio
async def test_large_directory_pages_keep_verification_and_budget(settings,tmp_path):
    settings.file_root = tmp_path/'public'
    stock = settings.file_root/'asset'/'stock'/'US'
    stock.mkdir(parents=True)
    raster = BytesIO()
    Image.new('RGB',(650,650)).save(raster,'PNG',compress_level=0)
    for i in range(65):
        (stock/f'T{i:02}.png').write_bytes(raster.getvalue())
    broker = settings.file_root/'asset'/'broker'
    broker.mkdir()
    (broker/'EX.png').write_bytes(raster.getvalue())
    app=create_app(settings)
    async with app.router.lifespan_context(app), AsyncClient(base_url='http://testserver',transport=ASGITransport(app=app)) as client:
        async def read(params):
            start=time.perf_counter()
            r=await client.get('/api/assets',params=params)
            print(params,'status',r.status_code,'ms',round(1000*(time.perf_counter()-start)))
            return r
        _VERIFIED_CACHE.clear()
        # No collection truncation: cold requests retain the existing byte budget.
        assert (await read({})).status_code == 503
        _VERIFIED_CACHE.clear()
        await app.state.asset_catalog_management.warm_default_previews()
        full=(await read({})).json()
        assert full['total']==66 and full['pageSize']==500 and not full['partial']
        assert len(full['assets'])==66 and all('?sha256=' in a['imageUrl'] for a in full['assets'])
        first=(await read({'pageSize':'10'})).json()
        assert first['total']==66 and first['pageSize']==10 and first['partial']
        assert len(first['assets'])==10 and all('?sha256=' in a['imageUrl'] for a in first['assets'])
        old = stock/'T00.png'
        prior = old.stat()
        replacement = stock/'temp'
        replacement.write_bytes(b'x' * prior.st_size)
        os.utime(replacement, ns=(prior.st_atime_ns, prior.st_mtime_ns))
        replacement.replace(old)
        changed=(await read({'pageSize':'10'})).json()
        assert next(a for a in changed['assets'] if a['code']=='T00')['imageUrl'] is None
        second=(await read({'page':'2','pageSize':'10'})).json()
        assert second['page']==2 and not ({a['id'] for a in first['assets']} & {a['id'] for a in second['assets']})
        last=(await read({'page':'999','pageSize':'10'})).json()
        assert last['page']==7 and len(last['assets'])==6
        assert (await read({'type':'stock','marketAvailability':'1'})).json()=={'markets':['US']}
        assert (await read({'type':'broker','icons':'1'})).json()['assets']
        _VERIFIED_CACHE.clear()
        excessive=await read({'type':'stock','paged':'1','pageSize':'100'})
        assert excessive.status_code==503 and '读取预算' in excessive.text
