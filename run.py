"""Start the AI Video Studio web app. Usage: python run.py [--port 8000]"""

import argparse

import uvicorn

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="AI Video Studio")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    print(f"\n  AI Video Studio -> http://{args.host}:{args.port}\n")
    uvicorn.run("app.main:app", host=args.host, port=args.port)
