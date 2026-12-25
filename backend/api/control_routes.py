"""D4 由 C 注册路由，A 将请求转交 Engine。"""

POST_PATHS = (
    "/sessions/{id}/messages",
    "/sessions/{id}/step",
    "/sessions/{id}/stop",
)
