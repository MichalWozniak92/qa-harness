# Migrations

Core files that change the shape of project data ship a migration, applied by `python3 qa.py upgrade`.

- `migrations/profile/NNNN_<name>.py`: defines `migrate(project: dict, root: Path) -> dict` for
  `config/project.json`. Applied names are stored in `applied_migrations` in the profile.
- `migrations/db/NNNN_<name>.sql`: database schema changes after the baseline `config/db/schema.sql`
  (version 1). Numbers start at 0002 without gaps; `PRAGMA user_version` tracks the applied version.
