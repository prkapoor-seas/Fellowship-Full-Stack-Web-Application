
@app.before_request
def _ensure_visitor_id():
    """
    Give every visitor a stable opaque id (a year-long cookie). The Analytics
    service uses it to assign and track A/B variants; see analytics_client.py.
    """
    if request.endpoint == "static":
        return
    visitor_id = request.cookies.get("visitor_id")
    g.visitor_id = visitor_id or uuid.uuid4().hex
    g.visitor_id_is_new = visitor_id is None


@app.after_request
def _persist_visitor_id(response):
    if g.get("visitor_id_is_new"):
        response.set_cookie(
            "visitor_id", g.visitor_id,
            max_age=60 * 60 * 24 * 365, samesite="Lax", httponly=True,
        )
    return response


@app.after_request
def _tag_app_version(response):
    """
    Report which release served the request (set per Deployment in k8s/), so
    canary traffic can be told apart from stable traffic.
    """
    response.headers["X-App-Version"] = os.environ.get("APP_VERSION", "dev")
    return response
