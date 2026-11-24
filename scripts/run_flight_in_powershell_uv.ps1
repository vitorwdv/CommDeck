Set-Location (Split-Path -Parent $PSScriptRoot)
uv run --locked python scripts\run_flight.py
pause
