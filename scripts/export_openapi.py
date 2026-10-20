"""
Exports OpenAPI 3.1 schema from the FastAPI application to docs/openapi.json.
"""

import json
import os
import sys

# Ensure project root is on sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.main import app

def export_openapi():
    os.makedirs("docs", exist_ok=True)
    schema = app.openapi()
    output_path = os.path.join("docs", "openapi.json")
    
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(schema, f, indent=2)
        
    print(f"Successfully exported OpenAPI schema to {output_path}")

if __name__ == "__main__":
    export_openapi()
