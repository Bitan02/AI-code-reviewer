# What broke and how I fixed it

Real notes, added as they happen. Format: date — symptom — root cause — fix.

- **2026-12-01 — Plan built on stale facts.** The first plan (written from memory) picked
  Gemini 2.5 Flash and Hugging Face Docker Spaces. A live check showed 2.5 Flash was
  deprecated and auto-rerouted to another model that same day, and Docker Spaces now need a
  paid plan. BugsInPy also turned out to have no license file. **Fix:** switched to Groq
  gpt-oss-120b + Render, use BugsInPy only as an index of commit SHAs, and moved all prices
  into `config/pricing.toml` with source and check date. **Lesson:** verify vendor facts
  before designing around them, and pin model IDs.
