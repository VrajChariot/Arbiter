from fastapi import FastAPI
from pydantic import BaseModel

app = FastAPI(title="API")


class Health(BaseModel):
    status: str


@app.get("/api/health", operation_id="health")
def health() -> Health:
    return Health(status="ok")
