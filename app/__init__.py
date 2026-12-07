"""Flask 应用工厂。

启动方式：
    本地：  .venv/bin/flask --app app run --host 0.0.0.0 --port 8000
    容器：  gunicorn -b 0.0.0.0:8000 app:app
"""

from __future__ import annotations

from flask import Flask

from .routes import bp


def create_app() -> Flask:
    app = Flask(__name__)
    # Flask 3：让 jsonify 直接输出 UTF-8 中文（旧的 JSON_AS_ASCII 配置已移除）
    app.json.ensure_ascii = False
    app.register_blueprint(bp)
    return app


# gunicorn / flask 自动发现的 WSGI 对象
app = create_app()
