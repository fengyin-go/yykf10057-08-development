"""业务路由汇总：所有模块共用一套资源路由，由领域服务完成分派。"""
from __future__ import annotations

from app.routers import archive, resource, pipeline

# archive 含 /api/archive/* 工作流端点，先于动态资源路由注册，避免被 {module} 抢占。
ROUTERS = [archive, resource, pipeline]
