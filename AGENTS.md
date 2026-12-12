# Agent instructions

- Never upload, print, commit, modify, or replace invoice originals. Do not execute the unrelated installers found in this workspace.
- Use synthetic document and mapping fixtures under `tests` for automation. Run real-beleg checks only with the local user's explicit data confirmation; report only sanitized status and public rule IDs.
- Keep runtime offline. Never enable the factur-x HTTP Schematron path. Fetch only public, SHA-256-pinned validation assets during setup, not while handling invoices.
- Preserve `Decimal`, source/confirmation states, and separate fail-closed XML, PDF/A, attachment and fidelity gates. Never describe independent CII-XML as XRechnung.
- Run `uv run --offline --locked ruff check src tests scripts` and the relevant `pytest` selection. Norm tests require the local resources documented in `README.md`; missing evidence is not a pass.
