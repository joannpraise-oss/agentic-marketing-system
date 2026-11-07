from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from core.errors import register_error_handlers
from core.log_config import configure_logging
from core.middleware import request_logging
from db.database import create_tables, engine
from routers.account import router as account_router
from routers.campaign import router
from routers.creative import router as creative_router
from services.storage import check_supabase_url

configure_logging()


@asynccontextmanager
async def lifespan(app: FastAPI):
    check_supabase_url()
    create_tables()
    yield
    engine.dispose()


app = FastAPI(lifespan=lifespan)

# Middleware added last is outermost: CORS must wrap logging so every response gets CORS headers.
app.middleware("http")(request_logging)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "https://agentic-marketing-ui.vercel.app", "https://brkeven.com", "https://www.brkeven.com", "https://app.brkeven.com"],
    # The login token travels in the Authorization header, not a cookie, so no credentials mode.
    allow_credentials=False,
    allow_methods=["GET", "POST"],
    allow_headers=["Authorization", "Content-Type", "X-Request-ID"],
    expose_headers=["X-Request-ID", "Retry-After"],
)
register_error_handlers(app)

app.include_router(router)
app.include_router(creative_router)
app.include_router(account_router)


@app.get("/")
def hello():
    return {"message": "Agentic Marketing Analyzer v1"}
