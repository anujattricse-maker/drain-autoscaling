import sys, time
from aiohttp import web

async def predict(request):
    await request.post()            # read the upload
    time.sleep(0.196)               # blocks the event loop on purpose, like the real service
    return web.json_response({"ranked": ["a person"]})

async def root(request): return web.Response(text="ok")

app = web.Application(client_max_size=10**8)
app.add_routes([web.post("/predict", predict), web.get("/", root)])
web.run_app(app, port=int(sys.argv[1]))