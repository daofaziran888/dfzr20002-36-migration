"""业务路由汇总：通用资源路由 + 跨模块会展引擎 + 导视 v2 模块别名。"""
from __future__ import annotations

from app.routers.resource import router as resource_router
from app.routers.exhibition_routes import exhibition_router
from app.routers.signage_routes import signage_router

# Match fixed exhibition/signage paths before /api/{module}/{entry_id}.
ROUTERS = [exhibition_router, signage_router, resource_router]
