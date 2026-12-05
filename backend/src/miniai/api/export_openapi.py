"""Print the OpenAPI document. Used to generate the frontend's TypeScript types."""

import json

from miniai.api.app import create_app
from miniai.settings import Settings

if __name__ == "__main__":
    app = create_app(Settings(store="memory"))
    print(json.dumps(app.openapi(), indent=2, ensure_ascii=False))
