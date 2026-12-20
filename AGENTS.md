# For AI coding assistants

The full briefing for this project is in [CLAUDE.md](CLAUDE.md): what the tool does,
what is proven and what is not, the architecture, the workflow, the rules for
changes and the plan. Read it before changing anything.

The three rules that matter most:

1. This repository carries no simulated servers, demo modes or sample data.
2. Every deployment step must be safe to run twice.
3. No secret may reach a log, a report, a URL or the browser.
