"""Development entry point:  python app.py
For production use:        python serve.py   (Waitress WSGI server)
"""
import os

from cms import create_app

app = create_app()

if __name__ == "__main__":
    app.run(debug=os.environ.get("FLASK_DEBUG", "1") == "1")
