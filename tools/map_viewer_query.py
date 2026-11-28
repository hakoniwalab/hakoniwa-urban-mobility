"""Query parameters shared by Urban's geographic map-viewer launchers."""

import json


def projection_query(frame: dict) -> dict[str, str]:
    projection = frame.get("horizontal_projection")
    if projection is None:
        return {}
    return {"horizontalProjection": json.dumps(projection, separators=(",", ":"))}
