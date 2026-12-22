import asyncio
import os
import subprocess
import sys
import unittest
from unittest.mock import patch

import httpx
import app


class VercelCompatibilityTests(unittest.TestCase):
    def test_vercel_requires_postgres_and_auth_configuration(self):
        env = dict(os.environ, VERCEL="1", DATABASE_URL="", SUPABASE_URL="",
                   SUPABASE_ANON_KEY="", APP_OWNER_USER_ID="", REQUIRE_AUTH="false")
        result = subprocess.run([sys.executable, "-c", "import app"], env=env,
                                cwd=app.BASE, capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Configuração de produção ausente", result.stderr)

    def test_same_origin_config_enables_login_on_vercel(self):
        async def request():
            transport = httpx.ASGITransport(app=app.app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                return await client.get("/static/config.js")

        with patch.object(app, "ON_VERCEL", True):
            response = asyncio.run(request())
        self.assertEqual(response.status_code, 200)
        self.assertIn("window.AUTH_REQUIRED = true", response.text)
        self.assertEqual(response.headers["cache-control"], "no-store")
