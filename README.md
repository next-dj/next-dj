# next.dj

[![PyPI version](https://img.shields.io/pypi/v/next.dj)](https://pypi.python.org/pypi/next.dj/)
[![PyPI Supported Python Versions](https://img.shields.io/pypi/pyversions/next.dj.svg)](https://pypi.python.org/pypi/next.dj/)
[![PyPI Supported Django Versions](https://img.shields.io/pypi/djversions/next.dj.svg)](https://pypi.python.org/pypi/next.dj/)
[![codecov](https://codecov.io/gh/next-dj/next-dj/graph/badge.svg?token=6RY9344W4E)](https://codecov.io/gh/next-dj/next-dj)

A next-gen framework based on Django without the tears.

> [!WARNING]
> This project is under active development. Treat releases as evolving until you validate behaviour for your workload.

## What is `next.dj`?

`next.dj` adds file-based routing with route groups and intercepting routes, nested `layout.djx` wrappers, reusable components with co-located assets, dependency-injected context and actions, forms that register themselves next to pages and dispatch through `{% form %}` and `{% action_url %}`, a multi-step `FormWizard`, partial rendering of `{% zone %}` regions, deferred loading and error boundaries streamed into one response, a client router that prefetches pages and keeps shared layouts on screen, request data loaders and pagers, response compression, per-view transactions, realtime topics over WebSocket and Server-Sent Events, access rules and object permissions declared on the page tree, page metadata rendered into `<head>`, sitemaps and `robots.txt` built from the page tree, and third-party scripts gated by visitor consent. Directories map to URLs. A `page.py` file turns a segment into a page. Configuration lives in the `NEXT_FRAMEWORK` mapping alongside standard Django settings.

## Documentation

Full documentation is available at https://next-dj.readthedocs.io/.

## Coding agents

The package ships an official [Agent Skill](https://agentskills.io) that matches the installed version. Link it into a project with `uvx library-skills install --skill next-dj-development --yes`, and see the [guide](https://next-dj.readthedocs.io/en/latest/content/howto/develop-with-a-coding-agent.html) for the options.

## Contributing

Contributions are welcome. `next.dj` aims to make Django development accessible to frontend developers. See [CONTRIBUTING.md](CONTRIBUTING.md) for the development setup and the review process.

## Sponsors

<a target="_blank" href="https://evrone.com">
    <img src="./docs/_static/img/evrone_sponsored.svg" width="130px" alt="Sponsored by Evrone" />
</a>

Sponsorship is welcome. It funds maintainer time for triage and review. To sponsor next.dj, open an issue in the repository.

## License

This project is licensed under the MIT License. See the [LICENSE](LICENSE) file for details.
