-- Version 1 of the studio database. Later changes go to migrations in db.py.
create table if not exists users(
  id integer primary key,
  login text not null unique collate nocase,
  display_name text not null,
  role text not null check(role in ('admin','member')),
  password_hash text,
  codex_enabled integer not null default 1,
  disabled integer not null default 0,
  created_at integer not null
);

create table if not exists invites(
  token_hash text primary key,
  user_id integer not null references users(id) on delete cascade,
  expires_at integer not null,
  used_at integer
);

create table if not exists sessions(
  token_hash text primary key,
  user_id integer not null references users(id) on delete cascade,
  created_at integer not null,
  expires_at integer not null
);

create table if not exists workers(
  id integer primary key,
  name text not null unique,
  token_hash text not null unique,
  created_at integer not null,
  last_seen integer,
  status_json text,
  revoked integer not null default 0
);

-- kind=sample: the master copy of the sample lives on the VPS; the PC keeps a cache keyed by sample_sha256.
-- kind=design: no sample, the voice is described in words (sent to the model as part of instruct).
create table if not exists voices(
  id integer primary key,
  owner_id integer references users(id),
  kind text not null check(kind in ('sample','design')),
  name text not null,
  language text,
  description text,
  shared integer not null default 0,
  consent integer not null default 0,
  sample_sha256 text,
  sample_path text,
  sample_bytes integer,
  original_path text,
  original_bytes integer,
  duration_ms integer,
  transcript text,
  status text not null default 'ready' check(status in ('ready','processing')),
  created_at integer not null,
  deleted_at integer
);

create table if not exists projects(
  id integer primary key,
  owner_id integer not null references users(id),
  title text not null,
  voice_id integer references voices(id),
  mood text,
  params_json text not null default '{}',
  pause_ms integer not null default 400,
  codex_thread_id text,
  codex_model text,
  codex_effort text,
  created_at integer not null,
  updated_at integer not null,
  deleted_at integer
);

create table if not exists project_members(
  project_id integer not null references projects(id) on delete cascade,
  user_id integer not null references users(id) on delete cascade,
  role text not null check(role in ('editor','listener')),
  primary key(project_id, user_id)
);

create table if not exists lines(
  id integer primary key,
  project_id integer not null references projects(id) on delete cascade,
  position real not null,
  text text not null,
  voice_id integer references voices(id),
  mood text,
  params_json text not null default '{}',
  pause_after_ms integer,
  selected_take_id integer,
  updated_at integer not null
);
create index if not exists lines_project on lines(project_id, position);

create table if not exists dictionary(
  id integer primary key,
  owner_id integer not null references users(id) on delete cascade,
  project_id integer references projects(id) on delete cascade,
  word text not null,
  replacement text not null,
  note text,
  created_at integer not null
);

-- One synthesis request = one future take. Long text is split into chunk jobs and joined on the VPS.
create table if not exists synth_requests(
  id integer primary key,
  user_id integer not null references users(id),
  purpose text not null check(purpose in ('quick','preview','line')),
  project_id integer references projects(id) on delete set null,
  line_id integer references lines(id) on delete set null,
  text_original text not null,
  text_final text not null,
  voice_id integer references voices(id),
  mood text,
  params_json text not null default '{}',
  priority integer not null,
  status text not null check(status in ('queued','running','done','failed','canceled')),
  chunk_count integer not null,
  take_id integer,
  error text,
  created_at integer not null,
  finished_at integer
);
create index if not exists synth_requests_user on synth_requests(user_id, id desc);

create table if not exists jobs(
  id integer primary key,
  kind text not null check(kind in ('synth','transcribe')),
  request_id integer references synth_requests(id) on delete cascade,
  chunk_index integer not null default 0,
  voice_id integer references voices(id),
  user_id integer not null references users(id),
  priority integer not null,
  status text not null check(status in ('queued','leased','done','failed','canceled')),
  payload_json text not null,
  chars integer not null default 0,
  attempts integer not null default 0,
  lease_id text,
  lease_expires_at integer,
  worker_id integer references workers(id),
  progress real,
  stage text,
  cancel_requested integer not null default 0,
  error text,
  result_path text,
  result_sha256 text,
  result_json text,
  elapsed_ms integer,
  created_at integer not null,
  started_at integer,
  finished_at integer
);
create index if not exists jobs_queue on jobs(status, priority desc, id);
create index if not exists jobs_request on jobs(request_id, chunk_index);

create table if not exists takes(
  id integer primary key,
  user_id integer not null references users(id),
  request_id integer references synth_requests(id) on delete set null,
  project_id integer references projects(id) on delete set null,
  line_id integer references lines(id) on delete set null,
  kind text not null check(kind in ('quick','preview','line')),
  audio_path text not null,
  audio_bytes integer not null,
  sha256 text not null,
  duration_ms integer,
  sample_rate integer,
  text text not null,
  voice_id integer,
  mood text,
  params_json text,
  keep integer not null default 0,
  created_at integer not null,
  deleted_at integer
);
create index if not exists takes_line on takes(line_id, id desc);

create table if not exists renders(
  id integer primary key,
  project_id integer not null references projects(id) on delete cascade,
  user_id integer not null references users(id),
  audio_path text not null,
  audio_bytes integer not null,
  duration_ms integer,
  take_ids_json text not null,
  created_at integer not null,
  deleted_at integer
);

create table if not exists codex_messages(
  id integer primary key,
  project_id integer not null references projects(id) on delete cascade,
  user_id integer references users(id),
  role text not null check(role in ('user','assistant')),
  status text not null default 'done' check(status in ('pending','done','error')),
  text text not null,
  operations_json text,
  applied_at integer,
  model text,
  effort text,
  created_at integer not null
);
create index if not exists codex_messages_project on codex_messages(project_id, id);

create table if not exists meta(key text primary key, value text);
