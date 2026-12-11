"""Print the extension API's OpenAPI document (input of the generated Python SDK)."""

import json

from miniai.settings import Settings
from miniai_ext.app import create_app

if __name__ == "__main__":
    app = create_app(Settings(store="memory"))
    print(json.dumps(app.openapi(), indent=2, ensure_ascii=False))
