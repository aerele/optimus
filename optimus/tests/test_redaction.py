# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""Pure-function tests for ``optimus/redaction.py``.

These cover the relocated render-time helpers (now also called from
the recorder patch at capture time). The tests don't depend on Frappe;
they exercise the regex + substring patterns directly so the same code
is provably equivalent in both call paths.
"""

import json
import time

import pytest

from optimus import redaction

# ---------------------------------------------------------------------------
# is_sensitive_key + redact_sensitive
# ---------------------------------------------------------------------------


class TestIsSensitiveKey:
	def test_default_patterns_match_case_insensitively(self):
		for key in (
			"password", "Password", "PWD", "api_key", "apiKey", "TOKEN",
			"secret_key", "CSRF", "Authorization", "Cookie",
			"encryption_key", "PRIVATE_KEY", "session_id",
		):
			assert redaction.is_sensitive_key(key), f"{key!r} should be flagged sensitive"

	def test_non_string_input_is_not_sensitive(self):
		for key in (None, 0, [], {}, b"password"):
			assert redaction.is_sensitive_key(key) is False

	def test_extra_keys_extend_defaults(self):
		assert redaction.is_sensitive_key("recovery_code", extra=("recovery_code",))
		# Default still matches even when extras supplied.
		assert redaction.is_sensitive_key("password", extra=("recovery_code",))

	def test_extra_keys_match_whatever_case_the_admin_typed(self):
		assert redaction.is_sensitive_key("X-Customer-Id", extra=("X-Customer-Id",))
		assert redaction.is_sensitive_key("tenantref", extra=("TenantRef",))
		assert redaction.is_sensitive_key("x" * 200 + "TenantRef", extra=("TENANTREF",))
		assert redaction.redact_sensitive({"X-Customer-Id": "CUST-42"}, extra_keys=("X-Customer-Id",)) != {"X-Customer-Id": "CUST-42"}

	def test_extra_keys_match_in_any_case_in_cut_off_json(self):
		text = '{"a": 1, TenantRef: abc'
		assert redaction.redact_string_value(text, ("TenantRef",)) == redaction.UNREADABLE_JSON
		assert redaction.redact_string_value(text, ("OtherRef",)) == text

	def test_benign_keys_pass_through(self):
		# Note: substring match means "csrf_disabled_flag" WOULD match
		# ("csrf" substring); the only safe benign keys are those whose
		# names share NO substring with any sensitive pattern.
		for key in ("name", "email", "title", "user", "enabled", "created_at"):
			assert redaction.is_sensitive_key(key) is False, f"{key!r} unexpectedly flagged"


class TestRedactSensitive:
	def test_flat_dict_redacts_default_keys(self):
		out = redaction.redact_sensitive({"password": "hunter2", "name": "Alice"})
		assert out == {"password": "<REDACTED:password>", "name": "Alice"}

	def test_nested_dict_and_list_are_walked(self):
		payload = {
			"form": {"username": "alice", "password": "hunter2"},
			"headers": [{"Authorization": "Bearer xyz"}, {"X-Custom": "ok"}],
		}
		out = redaction.redact_sensitive(payload)
		assert out["form"]["password"] == "<REDACTED:password>"
		assert out["form"]["username"] == "alice"
		assert out["headers"][0]["Authorization"] == "<REDACTED:Authorization>"
		assert out["headers"][1]["X-Custom"] == "ok"

	def test_extra_keys_extend_redaction(self):
		out = redaction.redact_sensitive(
			{"recovery_code": "abc123", "name": "Alice"},
			extra_keys=("recovery_code",),
		)
		assert out["recovery_code"] == "<REDACTED:recovery_code>"
		assert out["name"] == "Alice"

	def test_extra_keys_are_additive_not_replacement(self):
		"""A customer config that adds ``recovery_code`` must not
		accidentally stop redacting ``password``."""
		out = redaction.redact_sensitive(
			{"password": "x", "recovery_code": "y"},
			extra_keys=("recovery_code",),
		)
		assert out["password"] == "<REDACTED:password>"
		assert out["recovery_code"] == "<REDACTED:recovery_code>"

	def test_scalar_passes_through(self):
		assert redaction.redact_sensitive("hello") == "hello"
		assert redaction.redact_sensitive(42) == 42
		assert redaction.redact_sensitive(None) is None

	def test_input_is_not_mutated(self):
		original = {"password": "x", "name": "Alice"}
		out = redaction.redact_sensitive(original)
		assert original == {"password": "x", "name": "Alice"}, "input must be unchanged"
		assert out is not original

	def test_json_string_payload_is_redacted(self):
		"""savedocs sends the doc as a JSON string under a non-sensitive key."""
		doc = json.dumps({"doctype": "User", "name": "a@x.com", "new_password": "Hunter2!"})
		out = redaction.redact_sensitive({"action": "Save", "doc": doc})
		assert json.loads(out["doc"]) == {"doctype": "User", "name": "a@x.com", "new_password": "<REDACTED:new_password>"}

	def test_clean_or_invalid_json_string_is_unchanged(self):
		clean = '{"doctype": "Item",  "name": "X"}'
		assert redaction.redact_sensitive({"doc": clean})["doc"] == clean
		assert redaction.redact_sensitive({"doc": "{not json"})["doc"] == "{not json"

	def test_deeply_nested_json_string_becomes_the_marker_and_keeps_other_keys_redacted(self):
		deep = "[" * 100000 + "]" * 100000
		out = redaction.redact_sensitive({"pwd": "hunter2", "doc": deep})
		assert out["pwd"] == "<REDACTED:pwd>"
		assert out["doc"] == redaction.NESTED_TOO_DEEP

	def test_json_string_nesting_limit_is_exact_and_does_not_depend_on_the_parser(self, monkeypatch):
		# Interpreters differ on how deep json.loads goes before a RecursionError (3.14 limits
		# the C stack, not the call count), so the cap is measured on the text, not caught.
		limit = redaction._MAX_REDACT_DEPTH
		fits = "[" * limit + "]" * limit
		over = "[" * (limit + 1) + "]" * (limit + 1)
		assert redaction.redact_sensitive(fits) == fits
		assert redaction.redact_sensitive(over) == redaction.NESTED_TOO_DEEP
		# One level down already (the dict), so one fewer list fits.
		assert redaction.redact_sensitive({"doc": fits})["doc"] == redaction.NESTED_TOO_DEEP
		assert redaction.redact_sensitive({"doc": fits[1:-1]})["doc"] == fits[1:-1]

		def parse_deep(text, **kw):
			# A parser with room for any depth: it must not be asked to parse this at all.
			value = []
			for _ in range(5000):
				value = [value]
			return value

		monkeypatch.setattr(json, "loads", parse_deep)
		deep = "[" * 100000 + "]" * 100000
		assert redaction.redact_sensitive({"pwd": "x", "doc": deep}) == {
			"pwd": "<REDACTED:pwd>",
			"doc": redaction.NESTED_TOO_DEEP,
		}

	def test_brackets_inside_json_strings_do_not_count_as_nesting(self):
		text = json.dumps({"note": "[" * 500 + "{" * 500, "k": "a\\\"[[[["})
		assert redaction.redact_sensitive({"doc": text})["doc"] == text

	def test_nesting_scan_reads_string_escapes_like_json(self):
		limit = redaction._MAX_REDACT_DEPTH
		extra = "[" * (limit + 1)
		# An escaped backslash right before the closing quote ends the string, so the
		# brackets after it are real nesting.
		ended = r'["a\\"' + extra + "]" * (limit + 2)
		assert redaction.redact_sensitive({"doc": ended})["doc"] == redaction.NESTED_TOO_DEEP
		# An escaped quote and a [ escape keep the brackets inside their string.
		inside = r'["\"' + "[" * 200 + r'", "[["]'
		assert json.loads(inside)
		assert redaction.redact_sensitive({"doc": inside})["doc"] == inside

	def test_nesting_scan_leaves_unterminated_text_to_the_unreadable_path_and_counts_single_quoted_brackets(self):
		many = "[" * (redaction._MAX_REDACT_DEPTH + 50)
		unterminated = '{"a": "' + many + "}"
		assert redaction.redact_sensitive({"doc": unterminated})["doc"] == unterminated
		named = '{"password": "' + many + "}"
		assert redaction.redact_sensitive({"doc": named})["doc"] == redaction.UNREADABLE_JSON
		# Single quotes do not make a JSON string: its brackets are nesting, and it fails closed.
		single = "{'a': '" + many + "'}"
		assert redaction.redact_sensitive({"doc": single})["doc"] == redaction.NESTED_TOO_DEEP

	def test_nesting_scan_is_linear_on_an_unterminated_string_full_of_escaped_quotes(self):
		text = '["' + r"\"" * 100_000 + "]"
		started = time.perf_counter()
		assert redaction.redact_sensitive({"doc": text})["doc"] == text
		# The scan once retried from every escaped quote: minutes at this size.
		assert time.perf_counter() - started < 5

	def test_set_value_value_named_by_sensitive_fieldname(self):
		out = redaction.redact_sensitive({"doctype": "User", "fieldname": "new_password", "value": "Hunter2!"})
		assert out["value"] == "<REDACTED:new_password>"
		out = redaction.redact_sensitive({"doctype": "User", "fieldname": "full_name", "value": "Alice"})
		assert out["value"] == "Alice"


# ---------------------------------------------------------------------------
# redact_sql_literals + redact_call_queries
# ---------------------------------------------------------------------------


class TestRedactSqlLiterals:
	def test_default_columns_redact_equality_literal(self):
		out = redaction.redact_sql_literals(
			"SELECT * FROM `tabUser` WHERE password = 'hunter2'"
		)
		assert "hunter2" not in out
		assert "'<REDACTED>'" in out

	def test_redacts_like_and_in(self):
		assert "'<REDACTED>'" in redaction.redact_sql_literals(
			"SELECT 1 WHERE api_key LIKE 'sk-%'"
		)
		assert "'<REDACTED>'" in redaction.redact_sql_literals(
			"SELECT 1 WHERE token IN ('a', 'b', 'c')"
		)

	def test_redacts_double_quoted_literal(self):
		out = redaction.redact_sql_literals('UPDATE x SET secret = "shh" WHERE id = 1')
		assert "shh" not in out

	def test_compound_secret_columns_redacted(self):
		query = "SELECT name FROM `tabUser` WHERE `reset_password_key`='709dcc92' OR api_secret = 'abc'"
		out = redaction.redact_sql_literals(query)
		assert "709dcc92" not in out
		assert "abc" not in out

	def test_compound_non_secret_columns_pass_through(self):
		query = "SELECT * FROM t WHERE job_card='JC-1' AND credit_in_account_currency=5"
		assert redaction.redact_sql_literals(query) == query

	def test_non_sensitive_query_passes_through(self):
		query = "SELECT name, email FROM `tabUser` WHERE enabled = 1 ORDER BY name"
		assert redaction.redact_sql_literals(query) == query

	def test_empty_or_invalid_input(self):
		assert redaction.redact_sql_literals("") == ""
		assert redaction.redact_sql_literals(None) == ""
		# Non-string passes through too (we type-check defensively).
		assert redaction.redact_sql_literals(42) == 42 or redaction.redact_sql_literals(42) == ""

	def test_extra_columns_extend_redaction(self):
		query = "SELECT * FROM acc WHERE bank_account = '1234567890'"
		# Default: bank_account NOT in defaults → no redaction.
		assert "1234567890" in redaction.redact_sql_literals(query)
		# With extra: redacted.
		out = redaction.redact_sql_literals(query, extra_columns=("bank_account",))
		assert "1234567890" not in out
		assert "'<REDACTED>'" in out

	def test_extra_columns_are_additive(self):
		"""Custom config can't accidentally turn off the default password redaction."""
		query = "SELECT * FROM u WHERE password='x' AND bank_account='y'"
		out = redaction.redact_sql_literals(query, extra_columns=("bank_account",))
		assert "'x'" not in out
		assert "'y'" not in out


class TestRedactCallQueries:
	def test_mutates_calls_list_in_place(self):
		calls = [
			{"query": "SELECT 1 WHERE password='x'", "duration": 1.0},
			{"normalized_query": "WHERE token=?", "duration": 2.0},
		]
		redaction.redact_call_queries(calls)
		assert "'x'" not in calls[0]["query"]
		# Non-sensitive normalized_query (with placeholder, not literal) passes through.
		assert calls[1]["normalized_query"] == "WHERE token=?"

	def test_ignores_non_dict_entries(self):
		# Must not crash on malformed calls (e.g. mid-deploy garbage in Redis).
		redaction.redact_call_queries([None, "not a dict", {"query": "ok"}])

	def test_ignores_non_list_input(self):
		# Must not crash on dict-as-calls (defensive).
		redaction.redact_call_queries({"not": "a list"})
		redaction.redact_call_queries(None)


# ---------------------------------------------------------------------------
# scrub_secrets (PR-0a): API keys in log text
# ---------------------------------------------------------------------------

_TOK = "sk-live-0123456789abcdefXYZ"


class TestScrubSecrets:
	def test_masks_the_three_leak_shapes_seen_in_real_rows(self):
		cases = [
			# headers dict from _call_openai_chat / _http_post frames
			f"headers = {{'content-type': 'application/json', 'authorization': 'Bearer {_TOK}'}}",
			# provider dict (api_key is not the exact name Frappe's printer redacts)
			f"provider = {{'name': 'OpenAI', 'api_key': '{_TOK}', 'model': 'm'}}",
			# anthropic header
			f"headers = {{'x-api-key': '{_TOK}', 'anthropic-version': '2023-06-01'}}",
			# JSON-style double quotes
			f'{{"Authorization": "Bearer {_TOK}"}}',
			# bare Bearer in an exception message
			f"401 for Bearer {_TOK} at /v1/chat/completions",
			f"'authorization': 'Basic {_TOK}'",
		]
		for text in cases:
			out = redaction.scrub_secrets(text)
			assert _TOK not in out, text
			assert "********" in out

	def test_keeps_surrounding_structure(self):
		out = redaction.scrub_secrets(f"provider = {{'api_key': '{_TOK}', 'model': 'm'}}")
		assert out == "provider = {'api_key': '********', 'model': 'm'}"

	def test_leaves_empty_key_fields_and_plain_text_alone(self):
		for text in ("provider = {'api_key': ''}", "no secrets here", "Bearer short"):
			assert redaction.scrub_secrets(text) == text

	def test_literal_replacement(self):
		assert redaction.scrub_secrets(f"echoed {_TOK} back", literals=(_TOK,)) == "echoed ******** back"

	def test_short_or_empty_literals_are_ignored(self):
		# A test/misconfigured key like "k" must not shred ordinary words.
		assert redaction.scrub_secrets("keep kittens", literals=("k", "", None)) == "keep kittens"

	def test_a_literal_of_exactly_the_minimum_length_is_masked(self):
		# The boundary: an 8-character literal is replaced, a 7-character one is not.
		assert redaction.scrub_secrets("key=abcdefgh end", literals=("abcdefgh",)) == "key=******** end"
		assert redaction.scrub_secrets("key=abcdefg end", literals=("abcdefg",)) == "key=abcdefg end"

	@pytest.mark.parametrize("order", ["shorter_first", "longer_first"])
	@pytest.mark.parametrize("where", ["prefix", "inside"])
	def test_overlapping_literals_are_masked_longest_first(self, order, where):
		# The stored key and the key a request was sent with can overlap
		# (one inside the other). Masking the shorter one first would leave
		# the rest of the longer one in the text.
		longer = "sk-proj-abcdefgh12345678XYZ98765tail"
		shorter = longer[:16] if where == "prefix" else longer[8:24]
		literals = (shorter, longer) if order == "shorter_first" else (longer, shorter)
		out = redaction.scrub_secrets(f"echo {longer} and {shorter} end", literals=literals)
		assert out == "echo ******** and ******** end"

	def test_sorting_the_literals_keeps_them_in_redacted_names(self):
		# The sort key sees every literal: its frame must hold one only as
		# ``api_key`` (checked as each redaction frame returns).
		import sys

		literals = ("sk-proj-abcdefgh12345678", "sk-proj-abcdefgh12345678XYZ98765tail")
		offenders = set()

		def _profile(frame, event, arg):
			if event != "return" or frame.f_code.co_filename != redaction.__file__:
				return
			for name, value in frame.f_locals.items():
				held = [value] if isinstance(value, str) else list(value) if isinstance(value, (tuple, list)) else []
				if name not in ("api_key", "secret") and any(v in literals for v in held if isinstance(v, str)):
					offenders.add(f"{frame.f_code.co_name}.{name}")
		sys.setprofile(_profile)
		try:
			out = redaction.scrub_secrets(f"echo {literals[1]}", literals=literals)
		finally:
			sys.setprofile(None)
		assert out == "echo ********"
		assert offenders == set()

	def test_while_the_literals_are_sorted_scrub_secrets_holds_them_only_as_secret(self, monkeypatch):
		# The sort calls its key back in Python, where an interrupt can land
		# and leave with this frame: by then ``literals`` must be gone.
		import sys

		literals = ("sk-proj-abcdefgh12345678", "sk-proj-abcdefgh12345678XYZ98765tail")
		real_length = redaction._literal_length
		seen, offenders = [], set()

		def _spy(api_key):
			frame = sys._getframe(1)
			seen.append(frame.f_code.co_name)
			for name, value in frame.f_locals.items():
				held = [value] if isinstance(value, str) else list(value) if isinstance(value, (tuple, list)) else []
				if name not in ("api_key", "secret") and any(v in literals for v in held if isinstance(v, str)):
					offenders.add(name)
			return real_length(api_key)

		monkeypatch.setattr(redaction, "_literal_length", _spy)
		out = redaction.scrub_secrets(f"echo {literals[1]}", literals=literals)
		assert out == "echo ********"
		assert seen == ["scrub_secrets", "scrub_secrets"]
		assert offenders == set()

	def test_an_x_goog_api_key_entry_is_masked(self):
		text = "headers = {'content-type': 'application/json', 'x-goog-api-key': 'AIzaSyD-0123456789abcdef'}"
		assert redaction.scrub_secrets(text) == (
			"headers = {'content-type': 'application/json', 'x-goog-api-key': '********'}"
		)

	def test_idempotent(self):
		text = (
			f"headers = {{'authorization': 'Bearer {_TOK}'}}\n"
			f"provider = {{'api_key': '{_TOK}'}}\nBearer {_TOK}"
		)
		once = redaction.scrub_secrets(text, literals=(_TOK,))
		assert redaction.scrub_secrets(once, literals=(_TOK,)) == once

	def test_non_string_passthrough(self):
		assert redaction.scrub_secrets(None) is None
		assert redaction.scrub_secrets("") == ""

	def test_a_smart_quote_in_or_before_the_key_is_masked_whole(self):
		# Frame-local lines Frappe prints for the requests / http.client frames
		# when a pasted smart quote made the header unencodable (observed).
		mid = "sk-live-0123\u2019456789abcdef"
		lead = "\u2019sk-proj-0123456789abcdef\u2019"
		for text in (f"      value = 'Bearer {mid}'", f"      one_value = 'Bearer {lead}'"):
			out = redaction.scrub_secrets(text)
			assert out.endswith("= 'Bearer ********'"), out
			assert "456789abcdef" not in out

	def test_url_userinfo_is_masked(self):
		text = "POST http://user:s3cret-pass@10.0.0.5:11434/v1/chat/completions failed"
		out = redaction.scrub_secrets(text)
		assert out == "POST http://********@10.0.0.5:11434/v1/chat/completions failed"
		assert redaction.scrub_secrets(out) == out
		# a raw "@" in the password: masked up to the last "@" before the path
		raw_at = redaction.scrub_secrets("http://user:p@ss@w0rd@10.0.0.5/v1")
		assert raw_at == "http://********@10.0.0.5/v1"
		assert redaction.scrub_secrets(raw_at) == raw_at
		for plain in (
			"https://api.openai.com/v1", "https://github.com/frappe@v16", "mailto:a@b.example",
			'{"url":"http://x","owner":"a@b.example"}', "url = 'http://host',owner@example.com",
		):
			assert redaction.scrub_secrets(plain) == plain

	@pytest.mark.parametrize(
		("text", "masked"),
		[
			# http.client's putheader local: the header line it sends
			("      header = b'x-api-key: sk-ant-api03-OLDkey0123456789abcdef'",
			 "      header = b'x-api-key: ********'"),
			("      header = b'X-Goog-Api-Key: AIzaOLDkey0123456789abcdefghijklmnop'",
			 "      header = b'X-Goog-Api-Key: ********'"),
			("x-api-key: sk-ant-api03-OLDkey0123456789 rejected", "x-api-key: ******** rejected"),
			# a pasted smart quote, as the bytes repr shows it
			("      header = b'x-api-key: sk-ant-OLD0123\\xe2\\x80\\x99456789'",
			 "      header = b'x-api-key: ********'"),
			# http.client's own message for a value it cannot send
			("ValueError: Invalid header value b'sk-ant-api03-OLDkey0123456789\\n'",
			 "ValueError: Invalid header value b'********'"),
			('ValueError: Invalid header value b"sk-ant-OLD\'s-key-0123456789"',
			 'ValueError: Invalid header value b"********"'),
			# both quotes in the value: repr escapes the one it quotes with
			("ValueError: Invalid header value b'sk-ant-OLD\\'s\"key-0123456789' tail",
			 "ValueError: Invalid header value b'********' tail"),
			# requests' message for the same
			("InvalidHeader: Invalid leading whitespace, reserved character(s), or return character(s) "
			 "in header value: ' sk-ant-api03-OLDkey0123456789'",
			 "InvalidHeader: Invalid leading whitespace, reserved character(s), or return character(s) "
			 "in header value: '********'"),
		],
		ids=[
			"putheader", "goog", "bare-line", "smart-quote-bytes", "http-client-msg", "http-client-dq",
			"http-client-escaped-quote", "requests-msg",
		],
	)
	def test_an_x_api_key_header_value_is_masked_without_the_key(self, text, masked):
		# A key that is not the stored one (rotated away) is masked by shape:
		# the header line http.client builds and the messages that quote a
		# header value it cannot send.
		out = redaction.scrub_secrets(text, literals=("sk-new-stored-0123456789",))
		assert out == masked
		assert redaction.scrub_secrets(out) == out
		assert "OLD" not in out

	def test_an_x_api_key_value_in_json_escaped_text_keeps_the_json_valid(self):
		import json

		doc = {"error": "      header = b'x-api-key: sk-ant-OLD0123\\xe2\\x80\\x99456789'\nValueError: Invalid header value b'sk-ant-OLD0123456789\\n'"}
		out = redaction.scrub_secrets(json.dumps(doc))
		assert json.loads(out) == {"error": "      header = b'x-api-key: ********'\nValueError: Invalid header value b'********'"}
		# a JSON-escaped double quote right after the value stays whole
		curl = {"cmd": 'curl -H "x-api-key: sk-ant-OLDkey0123456789" https://api.anthropic.com'}
		out = redaction.scrub_secrets(json.dumps(curl))
		assert json.loads(out) == {"cmd": 'curl -H "x-api-key: ********" https://api.anthropic.com'}

	def test_short_or_masked_x_api_key_values_are_left(self):
		for plain in ("x-api-key: missing", "x-api-key: ********", "Invalid header value b'********'", "Invalid header value b''"):
			assert redaction.scrub_secrets(plain) == plain

	def test_url_userinfo_is_only_the_authority(self):
		# The credential shape is scheme://userinfo@host, with no "/", "?" or
		# "#" in the userinfo: an address in a query string or a fragment is
		# not a credential.
		for plain in (
			"POST https://llm.internal?to=a@b.com failed",
			"https://example.com/notify?to=a@b.com&cc=c@d.com",
			"https://example.com#contact=a@b.com",
			"http://host:8080?x=1@2",
		):
			assert redaction.scrub_secrets(plain) == plain
		assert redaction.scrub_secrets("https://user:p@ss@host/") == "https://********@host/"
		assert redaction.scrub_secrets("https://user:p@ss@host?to=a@b.com") == "https://********@host?to=a@b.com"
		assert redaction.scrub_secrets("https://user:pw@host#frag@x") == "https://********@host#frag@x"

	def test_json_escaped_text_stays_valid_json(self):
		# Deleted Document data is JSON: the smart quote is escaped as \u2019
		# and a JSON-style header dump escapes its double quotes.
		import json

		doc = {
			"error": "      value = 'Bearer sk-live-0123\u2019456789abcdef'\n next line",
			"method": 'dump {"Authorization": "Bearer sk-live-0123456789abcdefXYZ"} end',
		}
		out = redaction.scrub_secrets(json.dumps(doc))
		assert json.loads(out) == {
			"error": "      value = 'Bearer ********'\n next line",
			"method": 'dump {"Authorization": "Bearer ********"} end',
		}

	def test_the_key_sits_only_in_locals_the_log_formatters_redact(self, monkeypatch):
		# Frappe's traceback sanitizer redacts local names containing "secret"
		# or "key"; Sentry's denylist has "secret" and "api_key". If a pattern
		# ever raised, the with-context traceback of this frame must not print
		# the key under any other name (``literals`` is deleted first).
		class _Boom:
			def sub(self, *a, **k):
				raise RuntimeError("boom")

		monkeypatch.setattr(redaction, "_SECRET_PATTERNS", (_Boom(),))
		with pytest.raises(RuntimeError) as ei:
			redaction.scrub_secrets("text without it", literals=(_TOK,))
		tb = ei.value.__traceback__
		while tb.tb_frame.f_code.co_name != "scrub_secrets":
			tb = tb.tb_next
		holders = {name for name, value in tb.tb_frame.f_locals.items() if _TOK in repr(value)}
		assert holders == {"secret", "api_key"}


# ---------------------------------------------------------------------------
# key_literals: the one helper for the forms text holds a key in
# ---------------------------------------------------------------------------


class TestKeyLiterals:
	def test_raw_json_and_repr_forms_raw_first_without_duplicates(self):
		import json

		key = "sk-live-0123’quote\"back\\slash'tail"
		forms = redaction.key_literals(key)
		assert forms[0] == key
		assert json.dumps(key)[1:-1] in forms and repr(key)[1:-1] in forms
		assert len(forms) == len(set(forms)) == 3
		assert redaction.key_literals(_TOK) == (_TOK,)

	def test_no_key_is_empty(self):
		for value in (None, "", 0, b"sk-bytes-0123456789"):
			assert redaction.key_literals(value) == ()

	def test_the_minimum_length_and_placeholder_are_public(self):
		assert redaction.MIN_KEY_LEN == 8
		assert redaction.SECRET_PLACEHOLDER == "********"

	def test_a_repr_escaped_key_is_masked_through_the_literals(self):
		key = "sk-live-0123 456789abcdef"
		text = f"      api_key = {key!r}\n      held = {key!a}"
		out = redaction.scrub_secrets(text, literals=redaction.key_literals(key))
		assert "456789abcdef" not in out.split("held")[0]
		assert "0123\\xa0456789" not in out

	def test_every_user_shares_the_one_helper(self):
		from optimus import ai_fix, error_log_mask, maintenance

		key = 'sk-live-01\\23"45’67 89abcdef'
		assert ai_fix._key_literals(key) == redaction.key_literals(key)
		assert error_log_mask._key_literals(key) == redaction.key_literals(key)
		assert error_log_mask._MIN_KEY_LEN == redaction.MIN_KEY_LEN == maintenance._MIN_KEY_LEN
		assert error_log_mask._PLACEHOLDER == redaction.SECRET_PLACEHOLDER
		assert maintenance._holds_key({"error": f"x {repr(key)[1:-1]} y"}, ("error",), key)


class TestBytesHeaderValues:
	"""A header dict printed with bytes values (``{'x-api-key': b'...'}``, as
	urllib3 or a caller holds them) is masked like its str form."""

	@pytest.mark.parametrize(
		("text", "masked"),
		[
			("headers = {'x-api-key': b'sk-ant-api03-OLDkey0123456789abcdef'}",
			 "headers = {'x-api-key': b'********'}"),
			('headers = {"x-goog-api-key": b"AIzaSyOLDkey0123456789abcdefghijklmn"}',
			 'headers = {"x-goog-api-key": b"********"}'),
			("headers = {b'authorization': b'Bearer sk-OLDkey0123456789abcdef'}",
			 "headers = {b'authorization': b'Bearer ********'}"),
			# no bare shape takes this one: only the header entry does
			("headers = {'Authorization': b'token OLDapikeyvalue:OLDapisecretvalue'}",
			 "headers = {'Authorization': b'token ********'}"),
			("headers = {'x-api-key': 'sk-ant-api03-OLDkey0123456789abcdef'}",
			 "headers = {'x-api-key': '********'}"),
			('headers = {"x-goog-api-key": "AIzaSyOLDkey0123456789abcdefghijklmn"}',
			 'headers = {"x-goog-api-key": "********"}'),
			("headers = {'authorization': 'Bearer sk-OLDkey0123456789abcdef'}",
			 "headers = {'authorization': 'Bearer ********'}"),
		],
		ids=["x-api-key-bytes", "goog-bytes", "authorization-bytes", "authorization-token-bytes", "x-api-key-str", "goog-str", "authorization-str"],
	)
	def test_bytes_and_str_values_are_masked(self, text, masked):
		out = redaction.scrub_secrets(text)
		assert out == masked
		assert "OLD" not in out
		assert redaction.scrub_secrets(out) == out


class TestSchemeAndHeaderShapes:
	"""Bare Bearer / Basic / Token in any case, the Key and ApiKey header
	schemes and a bare api-key / api_key header line; ordinary prose stays."""

	@pytest.mark.parametrize(
		("text", "masked"),
		[
			("401 for bearer sk-OLDkey0123456789abcdef", "401 for bearer ********"),
			("BEARER sk-OLDkey0123456789abcdef rejected", "BEARER ******** rejected"),
			("sent Basic dXNlcjpPTERwYXNzd29yZDE= to the proxy", "sent Basic ******** to the proxy"),
			("header was token OLDapikey123:OLDsecret456", "header was token ********"),
			("TOKEN OLDapikey123:OLDsecret456", "TOKEN ********"),
			("Authorization: Key fal-OLDkey0123456789abcdef", "Authorization: Key ********"),
			("authorization: ApiKey OLDkeyvaluewithoutdigits", "authorization: ApiKey ********"),
			("      header = b'Authorization: key OLDkey0123456789'", "      header = b'Authorization: key ********'"),
			("headers = {'authorization': 'Key OLDkey0123456789abcdef'}", "headers = {'authorization': 'Key ********'}"),
			('headers = {"Authorization": "ApiKey OLDkey0123456789abcdef"}', 'headers = {"Authorization": "ApiKey ********"}'),
			("      header = b'api-key: 0123OLD456789abcdef0123456789ab'", "      header = b'api-key: ********'"),
			("api_key: sk-OLD0123456789abcdef in the request", "api_key: ******** in the request"),
			("Api-Key: 0123OLD456789abcdef0123456789ab", "Api-Key: ********"),
		],
		ids=[
			"bearer-lower", "bearer-upper", "basic", "token-lower", "token-upper", "authz-key",
			"authz-apikey", "authz-key-bytes-line", "dict-key", "dict-apikey", "api-key-line",
			"api_key-line", "api-key-mixed-case",
		],
	)
	def test_masked_without_the_key(self, text, masked):
		out = redaction.scrub_secrets(text, literals=("sk-new-stored-0123456789",))
		assert out == masked
		assert "OLD" not in out
		assert redaction.scrub_secrets(out) == out

	@pytest.mark.parametrize(
		"plain",
		[
			"the bearer of bad news arrived",
			"Token counts: 1200 prompt, 300 completion",
			"token expired at midnight",
			"basic information is missing",
			"Basic authentication failed for this user",
			"Primary Key constraint failed",
			"Key 1234567890 is a duplicate",
			"ApiKey rotation reminder",
			"api_key: required",
			"api-key: notconfigured",
			"api_key = 'x'",
			"Authorization failed for user administrator",
			"Authorization: Bearer ********",
			"token ********",
			"max_tokens exceeded for model gpt-4o-2024-08-06",
		],
	)
	def test_ordinary_prose_is_left(self, plain):
		assert redaction.scrub_secrets(plain) == plain
@pytest.mark.parametrize("prefix", [
	"{'x-api-key': '", '{"api-key": "', "{'api_key': b'",
	"{'Authorization': 'Key ", '{"Proxy-Authorization": "ApiKey ',
	"Invalid header value b'", 'in header value: "',
])
@pytest.mark.parametrize("ending", ["", "\nnext = 'ordinary value'", "\r\nnext = 'ordinary value'"])
def test_truncated_quoted_headers_are_masked_without_the_rotated_key(prefix, ending):
	from optimus.redaction import scrub_secrets

	secret = "Mq7Rt2Vx" * 4
	text = prefix + secret + "..." + ending
	masked = scrub_secrets(text)
	assert secret not in masked
	assert masked == prefix + "********" + ending
	assert scrub_secrets(masked) == masked


@pytest.mark.parametrize("prefix", ["{'api_key': '", "{'Authorization': 'Key ", "Invalid header value b'"])
@pytest.mark.parametrize("stars", range(1, 9))
def test_truncating_a_masked_header_does_not_expand_its_placeholder(prefix, stars):
	# A 140-character title can cut through the placeholder. Expanding it
	# again would move that title into the error on every scrub pass.
	text = prefix + "*" * stars
	assert redaction.scrub_secrets(text) == text
