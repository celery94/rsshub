import importlib.util
import unittest
from pathlib import Path
from unittest.mock import patch


SCRIPT_PATH = Path(__file__).with_name("azure_generate_image.py")
SPEC = importlib.util.spec_from_file_location("azure_generate_image", SCRIPT_PATH)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class FakeResponse:
    def __init__(self, status_code, *, headers=None, payload=None, text=""):
        self.status_code = status_code
        self.headers = headers or {}
        self._payload = payload
        self.text = text

    def json(self):
        if self._payload is None:
            raise ValueError("no JSON body")
        return self._payload


class AzureGenerateImageTests(unittest.TestCase):
    def test_flare_endpoint_auth_and_png_compression(self):
        endpoint = (
            "https://example.test/openai/deployments/gpt-image-2.6-flare/"
            "images/generations?api-version=preview"
        )

        self.assertEqual(MODULE.DEFAULT_DEPLOYMENT, "gpt-image-2.6-flare")
        self.assertEqual(
            MODULE._build_operation_url(endpoint, "ignored", "ignored", "edits"),
            endpoint.replace("/generations", "/edits"),
        )
        self.assertEqual(
            MODULE._build_headers("secret", auth_style="bearer"),
            {"Authorization": "Bearer secret"},
        )

        payload = MODULE._build_generation_payload(
            "A red fox",
            size="1024x1024",
            quality="low",
            output_format="png",
            output_compression=100,
            n=1,
            background="auto",
        )
        self.assertEqual(payload["output_compression"], 100)

    def test_legacy_endpoint_uses_matching_legacy_key(self):
        values = {
            "AZURE_API_KEY": "unrelated-key",
            "AZURE_OPENAI_ENDPOINT": "https://example.openai.azure.com",
            "AZURE_OPENAI_API_KEY": "openai-key",
        }

        with patch.object(MODULE, "_resolve_env", side_effect=values.get):
            endpoint, api_key, auth_style = MODULE._resolve_credentials(None, None)

        self.assertEqual(endpoint, values["AZURE_OPENAI_ENDPOINT"])
        self.assertEqual(api_key, values["AZURE_OPENAI_API_KEY"])
        self.assertEqual(auth_style, "api-key")

    def test_resource_root_uses_v1_generation_endpoint(self):
        self.assertEqual(
            MODULE._build_operation_url(
                "https://example.openai.azure.com",
                "gpt-image-2.6-flare",
                "preview",
                "generations",
            ),
            "https://example.openai.azure.com/openai/v1/images/"
            "generations?api-version=preview",
        )

    def test_retry_after_header_waits_before_repeating_request(self):
        calls = []
        sleeps = []
        responses = [
            FakeResponse(429, headers={"Retry-After": "7"}),
            FakeResponse(200),
        ]

        def post(url, **kwargs):
            calls.append((url, kwargs))
            return responses[len(calls) - 1]

        result = MODULE._post_with_rate_limit_retry(
            post,
            "https://example.test/images/generations",
            headers={"Content-Type": "application/json"},
            timeout=120,
            max_rate_limit_retries=1,
            sleep=sleeps.append,
            json={"prompt": "A fox"},
        )

        self.assertIs(result, responses[1])
        self.assertEqual(len(calls), 2)
        self.assertEqual(sleeps, [7.0])
        self.assertEqual(calls[0], calls[1])

    def test_rate_limit_message_supplies_wait_time(self):
        response = FakeResponse(
            429,
            payload={"error": {"message": "Please retry after 19 seconds."}},
        )

        self.assertEqual(MODULE._rate_limit_wait_seconds(response, 0), 19.0)

    def test_rate_limit_without_hint_uses_capped_backoff(self):
        response = FakeResponse(429)

        self.assertEqual(MODULE._rate_limit_wait_seconds(response, 0), 30.0)
        self.assertEqual(MODULE._rate_limit_wait_seconds(response, 10), 300.0)

    def test_non_rate_limit_errors_are_not_retried(self):
        calls = []
        sleeps = []
        response = FakeResponse(500, text="server error")

        def post(url, **kwargs):
            calls.append(url)
            return response

        result = MODULE._post_with_rate_limit_retry(
            post,
            "https://example.test/images/generations",
            headers={},
            timeout=120,
            max_rate_limit_retries=5,
            sleep=sleeps.append,
        )

        self.assertIs(result, response)
        self.assertEqual(calls, ["https://example.test/images/generations"])
        self.assertEqual(sleeps, [])

    def test_exhausted_rate_limit_retries_return_last_response(self):
        calls = []
        sleeps = []
        responses = [
            FakeResponse(429, headers={"Retry-After": "3"}),
            FakeResponse(429, headers={"Retry-After": "3"}),
        ]

        def post(url, **kwargs):
            calls.append(url)
            return responses[len(calls) - 1]

        result = MODULE._post_with_rate_limit_retry(
            post,
            "https://example.test/images/generations",
            headers={},
            timeout=120,
            max_rate_limit_retries=1,
            sleep=sleeps.append,
        )

        self.assertIs(result, responses[1])
        self.assertEqual(len(calls), 2)
        self.assertEqual(sleeps, [3.0])

    def test_retry_runs_before_attempt_and_can_rewind_files(self):
        attempts = []
        responses = [
            FakeResponse(429, headers={"Retry-After": "1"}),
            FakeResponse(200),
        ]

        def post(url, **kwargs):
            return responses[len(attempts) - 1]

        MODULE._post_with_rate_limit_retry(
            post,
            "https://example.test/images/edits",
            headers={},
            timeout=120,
            max_rate_limit_retries=1,
            sleep=lambda seconds: None,
            before_attempt=lambda: attempts.append("rewind"),
        )

        self.assertEqual(attempts, ["rewind", "rewind"])


if __name__ == "__main__":
    unittest.main()
