
from fastapi import FastAPI

app = FastAPI(
    title="NightOwl",
    description="Autonomous Code Quality Engineer",
    version="0.1.0",
)


@app.get("/")
def root():
    return {
        "project": "NightOwl",
        "message": "Autonomous Code Quality Engineer",
        "status": "running",
    }


@app.get("/health")
def health_check():
    return {
        "status": "healthy",
        "service": "nightowl-api",
    }
