import uvicorn

from engine.app import app
from engine.config import ORIGIN, PORT

if __name__ == "__main__":
    print(f"Agent search engine listening on {ORIGIN}", flush=True)
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning")
