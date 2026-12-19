import secrets
from pathlib import Path

keys=Path(__file__).resolve().with_name(".env")
if not keys.exists():
    with keys.open("x",encoding="ascii") as f:
        for name in ("V3_JWT_SECRET","V3_ADMIN_KEY"):
            print(name+"="+secrets.token_hex(32),file=f)
print("Local settings ready. Keep .env private.")
