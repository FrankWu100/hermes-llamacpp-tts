"""Desktop configuration uses the same validated patch as the agent."""

def setup(router, C) -> None:
    @router.get("/settings")
    def get_settings() -> dict:
        return {"ok": True, "settings": C._effective_settings()}

    @router.post("/settings")
    def post_settings(payload: dict) -> dict:
        try:
            return C._save_settings(payload)
        except (Exception, SystemExit):
            return {"ok": False, "kind": "write", "message": "Unable to update Hermes settings."}
