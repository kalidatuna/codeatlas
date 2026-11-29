# Boundary rule examples

These are starting points, not framework-specific lint plugins. CodeAtlas checks resolved call edges between files matching the `from` and `forbid` globs, not every import statement or runtime dependency. Adjust the paths to your repository layout (for example, add `src/` or `app/` prefixes). Each example leaves the minimum health score at zero so that the boundary rules can be tried without choosing a health threshold first.

Copy one of the linked TOML files into the root of your project as `.codeatlas.toml`. With `origin/main` available locally, run the command from the project root:

```sh
codeatlas check . --baseline origin/main
```

This checks for new violations relative to the baseline, including new cycles. To see existing violations as well, run `codeatlas check .` instead. Fetch sufficient Git history in CI for the baseline ref to be available.

## [Django](django.toml)

Assumes `accounts/` and `orders/` apps with `views.py`, `models.py` and optional `templatetags/` directories. List each cross-app pair explicitly so calls to an app’s own models remain allowed. Template tags should not call views. Add equivalent rules for additional apps or split `views/` and `models/` packages. These rules flag resolved calls across those boundaries; an unused model import is not necessarily detected.

## [React / Next.js](react-nextjs.toml)

Assumes `components/`, `pages/`, `api/` and `lib/` directories. Reusable components should not depend on page or API handlers, and library helpers should not call UI components or pages. The `pages/*` rule also covers `pages/api/`. Adapt the globs if your project uses the App Router or a different directory structure. Calls to HTTP endpoints are not automatically the same as calls to handler symbols.

## [Clean / hexagonal architecture](hexagonal.toml)

Assumes `domain/`, `infrastructure/` and `adapters/`. Keep business logic independent of concrete infrastructure or adapters. Domain code can define ports or interfaces for outer layers to implement; the rules forbid resolved calls from domain files into the two outer directories.

## [FastAPI](fastapi.toml)

Assumes `routers/`, `services/` and `repositories/`. Route handlers delegate to services, and services delegate to repositories. The rules forbid shortcuts directly from routers to repositories and reverse calls into higher layers, while leaving the intended forward calls allowed.
