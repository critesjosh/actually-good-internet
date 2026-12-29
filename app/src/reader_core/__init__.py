"""The code of Actually Good Internet that doesn't depend on Cloudflare.

Everything here is pure Python so it can run both locally (CPython) and in
Cloudflare Python Workers (Pyodide). Network access is injected through the
``Fetcher`` protocol in ``reader_core.http`` so parsing stays testable offline.
"""
