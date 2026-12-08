"""Production server using Waitress (works on Windows and Linux).

    pip install waitress
    set SECRET_KEY=<long random string>        (PowerShell: $env:SECRET_KEY="...")
    python serve.py --port 8000
"""
import argparse

from waitress import serve

from cms import create_app

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Run CoursePro with Waitress")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--threads", type=int, default=8)
    opts = parser.parse_args()
    print(f"CoursePro running on http://{opts.host}:{opts.port}  (Ctrl+C to stop)")
    serve(create_app(), host=opts.host, port=opts.port, threads=opts.threads)
