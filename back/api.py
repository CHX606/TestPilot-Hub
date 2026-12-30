"""TestPilot Hub 后端启动入口（uvicorn back.api:app --port 18000）。"""

from back.interfaces.http.app import create_hub_app

app = create_hub_app()
