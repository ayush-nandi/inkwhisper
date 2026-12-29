# InkWhisper Live Voice Agent (Phase 1)

Isolated Python 3.12 LiveKit Agents worker powering hands-free Live Voice Mode.

## Local development

1. Create and activate an isolated venv:
   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -r requirements.txt
   ```
2. Copy `.env.example` to `.env` and fill in:
   - `LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET`
   - `SARVAM_API_KEY`
   - `INKWHISPER_API_URL` (e.g. `http://localhost:8000`)
3. Make sure the FastAPI backend has matching `LIVEKIT_*` values and a random `VOICE_SESSION_SIGNING_SECRET` (>= 32 chars) in `backend/.env`.
4. Start the worker locally:
   ```bash
   python agent.py dev
   ```

## Compatibility notes (`livekit-plugins-sarvam==1.9.7`)

- Uses `sarvam.STTRealtime(model="saaras:v4", stream_type="fast")` with server-side VAD (`vad=None`).
- Uses `sarvam.TTS(model="bulbul:v4-flash")` with InkWhisper's single-voice speaker IDs.
- For `ta-IN` and `te-IN`, `agent.py` maps to plugin-allowlisted speakers (`gokul_ta_narration`, `kavitha_te_narration`).
- `ml-IN` and `od-IN` currently have no entries in `livekit-plugins-sarvam==1.9.7`'s static `bulbul:v4-flash` allowlist and fail with a clear error until the plugin allowlist adds them.
