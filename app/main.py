"""HTTP layer: GET /health and POST /decide."""
import json
import logging

from starlette.applications import Starlette
from starlette.responses import Response
from starlette.routing import Route

from .compiler import Compiler
from .night import Night
from .validation import ApiError, parse_body, validate

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("nightwatch")


def reply(status, body):
    return Response(json.dumps(body), status, media_type="application/json")


def create_app(compiler=None):
    compiler = compiler or Compiler()
    nights = {}

    async def health(request):
        return reply(200, {"status": "ok"})

    async def decide(request):
        try:
            raw = parse_body(await request.body())
            event = validate(raw)
            night = nights.get(event["session_id"])
            if night is None:
                if event["type"] != "SESSION_START":
                    raise ApiError(400, "UNKNOWN_SESSION")
                night = nights[event["session_id"]] = Night(event, compiler)
            status, body = await night.submit(raw, event)
            return reply(status, body)
        except ApiError as e:
            log.info("rejected: %s", e)
            return reply(e.status, {"error": e.code})
        except Exception:
            # A crash before the event is stored changes no state; a JSON 400 beats a plain-text 500.
            log.exception("UNEXPECTED ERROR in /decide")
            return reply(400, {"error": "INVALID_FIELD"})

    app = Starlette(routes=[
        Route("/health", health, methods=["GET"]),
        Route("/decide", decide, methods=["POST"]),
    ])
    app.state.nights = nights
    return app


app = create_app()
