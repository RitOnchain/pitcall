# Changelog

## 0.1.0 (2026-12-16)

First release.

- **Voice to order.** Hold Space and talk, or type. A built-in phrase grammar turns plain orders into one command line with no model and no key.
- **The co-pilot.** For every trade, unasked: size from your risk, a stop, the setup's name, how that setup went before on this market, the case against, overlap with what you hold, and your own record from the journal. It speaks up while a trade is open.
- **Risk limits in a file**, enforced in code before every order. A broken file stops new trades. Getting out is never blocked.
- **Kill switch.** "Stop everything", the button, or Esc twice.
- **Optional model** for free-form speech: OpenAI, Anthropic, Gemini, OpenRouter, Groq, DeepSeek, or a model on your own machine. Its orders always wait for your confirm.
- **Speech-to-text** from the browser, a hosted service, or a Whisper server that keeps audio on your computer.
- **Prices** from Binance's public market-data endpoint, or the built-in simulator when offline.
- **Cockpit** in the browser, served from 127.0.0.1 with a per-session token. No framework, no build step, nothing loaded from the network.
- Command line: `pitcall`, `demo`, `say`, `status`, `journal`, `doctor`, `reset`.
