PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

-- ============ 基础 ============
CREATE TABLE IF NOT EXISTS users (
  id            TEXT PRIMARY KEY,
  display_name  TEXT NOT NULL,
  timezone      TEXT NOT NULL DEFAULT 'Asia/Shanghai',
  created_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS meta (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

-- 原始输入与解析结果分离保存
CREATE TABLE IF NOT EXISTS interaction_records (
  id              TEXT PRIMARY KEY,
  user_id         TEXT NOT NULL REFERENCES users(id),
  channel         TEXT NOT NULL DEFAULT 'web'
                  CHECK (channel IN ('web','voice','agent','system')),
  raw_text        TEXT NOT NULL,
  normalized      TEXT,
  items           TEXT NOT NULL,          -- JSON: 解析出的结构化条目
  result          TEXT,                   -- JSON: 实际执行结果
  status          TEXT NOT NULL DEFAULT 'received'
                  CHECK (status IN ('received','processed','needs_approval','needs_clarification','failed')),
  dedupe_key      TEXT UNIQUE,
  created_at      TEXT NOT NULL,
  updated_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_interactions_time ON interaction_records(created_at);

-- ============ 业务主干 ============
CREATE TABLE IF NOT EXISTS goals (
  id            TEXT PRIMARY KEY,
  user_id       TEXT NOT NULL REFERENCES users(id),
  title         TEXT NOT NULL,
  description   TEXT,
  category      TEXT,
  start_date    TEXT NOT NULL,
  target_date   TEXT,
  priority      INTEGER NOT NULL DEFAULT 2 CHECK (priority BETWEEN 1 AND 5),
  success_criteria TEXT,
  status        TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active','paused','achieved','archived')),
  progress_pct  INTEGER NOT NULL DEFAULT 0 CHECK (progress_pct BETWEEN 0 AND 100),
  version       INTEGER NOT NULL DEFAULT 1,
  source_interaction_id TEXT,
  created_at    TEXT NOT NULL,
  updated_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_goals_status ON goals(user_id, status);

CREATE TABLE IF NOT EXISTS plans (
  id            TEXT PRIMARY KEY,
  goal_id       TEXT NOT NULL REFERENCES goals(id) ON DELETE CASCADE,
  version       INTEGER NOT NULL,
  status        TEXT NOT NULL DEFAULT 'draft'
                CHECK (status IN ('draft','active','superseded','rejected')),
  strategy      TEXT NOT NULL,
  start_date    TEXT NOT NULL,
  end_date      TEXT NOT NULL,
  superseded_by TEXT REFERENCES plans(id),
  created_at    TEXT NOT NULL,
  approved_at   TEXT,
  UNIQUE (goal_id, version)
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_plans_active ON plans(goal_id) WHERE status = 'active';

CREATE TABLE IF NOT EXISTS tasks (
  id                TEXT PRIMARY KEY,
  plan_id           TEXT REFERENCES plans(id) ON DELETE CASCADE,
  goal_id           TEXT REFERENCES goals(id) ON DELETE CASCADE,
  title             TEXT NOT NULL,
  description       TEXT,
  category          TEXT,
  scheduled_date    TEXT,
  start_time        TEXT,
  duration_min      INTEGER NOT NULL DEFAULT 30 CHECK (duration_min > 0),
  min_duration_min  INTEGER NOT NULL DEFAULT 1 CHECK (min_duration_min > 0),
  is_minimum_kept   INTEGER NOT NULL DEFAULT 0 CHECK (is_minimum_kept IN (0,1)),
  deadline_at       TEXT,
  priority          INTEGER NOT NULL DEFAULT 2 CHECK (priority BETWEEN 1 AND 5),
  status            TEXT NOT NULL DEFAULT 'todo'
                    CHECK (status IN ('todo','doing','done','skipped','cancelled')),
  version           INTEGER NOT NULL DEFAULT 1,
  idempotency_key   TEXT NOT NULL UNIQUE,
  source_interaction_id TEXT,
  created_at        TEXT NOT NULL,
  updated_at        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tasks_day ON tasks(scheduled_date, status);
CREATE INDEX IF NOT EXISTS idx_tasks_plan ON tasks(plan_id);
CREATE INDEX IF NOT EXISTS idx_tasks_goal ON tasks(goal_id);

CREATE TABLE IF NOT EXISTS events (
  id            TEXT PRIMARY KEY,
  user_id       TEXT NOT NULL REFERENCES users(id),
  title         TEXT NOT NULL,
  kind          TEXT NOT NULL DEFAULT 'personal'
                CHECK (kind IN ('exam','meeting','personal','health','social','work','travel','study','other')),
  start_at      TEXT NOT NULL,
  end_at        TEXT NOT NULL,
  location      TEXT,
  all_day       INTEGER NOT NULL DEFAULT 0 CHECK (all_day IN (0,1)),
  impact_level  TEXT NOT NULL DEFAULT 'medium'
                CHECK (impact_level IN ('low','medium','high')),
  source        TEXT NOT NULL DEFAULT 'internal',
  external_id   TEXT,
  version       INTEGER NOT NULL DEFAULT 1,
  source_interaction_id TEXT,
  created_at    TEXT NOT NULL,
  updated_at    TEXT NOT NULL,
  CHECK (end_at > start_at)
);
CREATE INDEX IF NOT EXISTS idx_events_range ON events(start_at, end_at);

-- ============ 记忆与本体 ============
CREATE TABLE IF NOT EXISTS memories (
  id              TEXT PRIMARY KEY,
  user_id         TEXT NOT NULL REFERENCES users(id),
  type            TEXT NOT NULL
                  CHECK (type IN ('profile','semantic','episodic','procedural','task')),
  key             TEXT NOT NULL,
  content         TEXT NOT NULL,
  normalized      TEXT,
  source_type     TEXT NOT NULL
                  CHECK (source_type IN ('user_explicit','agent_inferred','user_correction','system')),
  source_ref      TEXT,
  confidence      REAL NOT NULL DEFAULT 0.5 CHECK (confidence BETWEEN 0 AND 1),
  status          TEXT NOT NULL DEFAULT 'candidate'
                  CHECK (status IN ('candidate','confirmed','rejected','superseded')),
  sensitivity     TEXT NOT NULL DEFAULT 'normal'
                  CHECK (sensitivity IN ('normal','sensitive')),
  valid_from      TEXT NOT NULL,
  valid_to        TEXT,
  supersedes_id   TEXT REFERENCES memories(id),
  embedding       BLOB,
  embedding_model TEXT,
  source_interaction_id TEXT,
  created_at      TEXT NOT NULL,
  updated_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_memories_lookup ON memories(user_id, type, status);

CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(
  memory_id UNINDEXED,
  key,
  content,
  tokenize='unicode61'
);

CREATE TABLE IF NOT EXISTS relations (
  id          TEXT PRIMARY KEY,
  from_type   TEXT NOT NULL,
  from_id     TEXT NOT NULL,
  to_type     TEXT NOT NULL,
  to_id       TEXT NOT NULL,
  rel_type    TEXT NOT NULL
              CHECK (rel_type IN ('belongs_to','depends_on','supports','conflicts_with','related_to')),
  weight      REAL NOT NULL DEFAULT 1.0,
  created_at  TEXT NOT NULL,
  UNIQUE (from_type, from_id, to_type, to_id, rel_type)
);
CREATE INDEX IF NOT EXISTS idx_rel_from ON relations(from_type, from_id, rel_type);
CREATE INDEX IF NOT EXISTS idx_rel_to   ON relations(to_type, to_id, rel_type);

-- ============ 提案 / 反馈 / 执行 ============
CREATE TABLE IF NOT EXISTS proposals (
  id                TEXT PRIMARY KEY,
  user_id           TEXT NOT NULL REFERENCES users(id),
  kind              TEXT NOT NULL
                    CHECK (kind IN ('goal_create','plan_create','plan_adjust',
                                    'task_update','event_create','event_update',
                                    'memory_confirm','goal_update','task_batch_update',
                                    'task_delete','event_cancel','event_batch')),
  title             TEXT NOT NULL,
  target_type       TEXT NOT NULL,
  target_id         TEXT,
  expected_version  INTEGER,
  payload           TEXT NOT NULL,
  rationale         TEXT NOT NULL,
  diff              TEXT,
  status            TEXT NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending','approved','rejected','expired','applied','failed')),
  idempotency_key   TEXT NOT NULL UNIQUE,
  parent_proposal_id TEXT REFERENCES proposals(id),
  created_at        TEXT NOT NULL,
  expires_at        TEXT NOT NULL,
  decided_at        TEXT,
  applied_at        TEXT,
  error             TEXT
);
CREATE INDEX IF NOT EXISTS idx_proposals_open ON proposals(user_id, status, expires_at);

CREATE TABLE IF NOT EXISTS feedback (
  id            TEXT PRIMARY KEY,
  proposal_id   TEXT REFERENCES proposals(id),
  user_id       TEXT NOT NULL REFERENCES users(id),
  action        TEXT NOT NULL
                CHECK (action IN ('accept','reject','modify','explain','correct')),
  reason_code   TEXT,
  free_text     TEXT,
  scope         TEXT NOT NULL DEFAULT 'one_off'
                CHECK (scope IN ('one_off','long_term','fact_correction','permission')),
  created_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS execution_logs (
  id              TEXT PRIMARY KEY,
  proposal_id     TEXT REFERENCES proposals(id),
  tool_name       TEXT NOT NULL,
  args_hash       TEXT NOT NULL,
  idempotency_key TEXT UNIQUE,
  status          TEXT NOT NULL CHECK (status IN ('started','success','failed','skipped')),
  summary         TEXT,
  before_state    TEXT,
  after_state     TEXT,
  error           TEXT,
  actor           TEXT NOT NULL DEFAULT 'user',
  started_at      TEXT NOT NULL,
  finished_at     TEXT
);
CREATE INDEX IF NOT EXISTS idx_logs_time ON execution_logs(started_at);

-- ============ 偏好 / 权限 / 会话 / 建议 ============
CREATE TABLE IF NOT EXISTS preferences (
  id            TEXT PRIMARY KEY,
  user_id       TEXT NOT NULL REFERENCES users(id),
  key           TEXT NOT NULL,
  value         TEXT NOT NULL,
  scope         TEXT NOT NULL DEFAULT 'global',
  status        TEXT NOT NULL DEFAULT 'confirmed'
                CHECK (status IN ('candidate','confirmed','revoked')),
  confidence    REAL NOT NULL DEFAULT 1.0,
  source_memory_id TEXT REFERENCES memories(id),
  created_at    TEXT NOT NULL,
  updated_at    TEXT NOT NULL,
  UNIQUE (user_id, key, scope)
);

CREATE TABLE IF NOT EXISTS permissions (
  id          TEXT PRIMARY KEY,
  user_id     TEXT NOT NULL REFERENCES users(id),
  scope       TEXT NOT NULL,
  level       TEXT NOT NULL CHECK (level IN ('auto','ask','deny')),
  config      TEXT,
  updated_at  TEXT NOT NULL,
  UNIQUE (user_id, scope)
);

CREATE TABLE IF NOT EXISTS conversations (
  id                    TEXT PRIMARY KEY,
  user_id               TEXT NOT NULL REFERENCES users(id),
  deepworks_session_id  TEXT NOT NULL,
  channel               TEXT NOT NULL DEFAULT 'web',
  started_at            TEXT NOT NULL,
  last_active_at        TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS messages (
  id                    TEXT PRIMARY KEY,
  conversation_id       TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
  role                  TEXT NOT NULL CHECK (role IN ('user','assistant','system')),
  content               TEXT NOT NULL,
  tool_calls            TEXT,
  deepworks_message_id  TEXT,
  created_at            TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_conv ON messages(conversation_id, created_at);

CREATE TABLE IF NOT EXISTS suggestions (
  id            TEXT PRIMARY KEY,
  user_id       TEXT NOT NULL REFERENCES users(id),
  dedupe_key    TEXT NOT NULL UNIQUE,
  kind          TEXT NOT NULL,
  title         TEXT NOT NULL,
  detail        TEXT,
  proposal_id   TEXT REFERENCES proposals(id),
  status        TEXT NOT NULL DEFAULT 'open'
                CHECK (status IN ('open','shown','dismissed','resolved','snoozed')),
  shown_count   INTEGER NOT NULL DEFAULT 0,
  last_shown_at TEXT,
  cooldown_until TEXT,
  created_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_suggestions_open ON suggestions(user_id, status);

-- ============ 健康（Phase 2） ============
-- 全部为用户自报或演示数据，只用于生活安排参考，不做医学判断。
CREATE TABLE IF NOT EXISTS health_records (
  id                    TEXT PRIMARY KEY,
  user_id               TEXT NOT NULL REFERENCES users(id),
  record_date           TEXT NOT NULL,
  record_type           TEXT NOT NULL CHECK (record_type IN
                          ('sleep','energy','mood','exercise','diet','symptom','water','screen','study_load')),
  value_num             REAL,
  value_text            TEXT,
  unit                  TEXT,
  note                  TEXT,
  source                TEXT NOT NULL DEFAULT 'user'
                        CHECK (source IN ('user','agent','demo','device')),
  sensitivity           TEXT NOT NULL DEFAULT 'sensitive'
                        CHECK (sensitivity IN ('normal','sensitive')),
  status                TEXT NOT NULL DEFAULT 'active'
                        CHECK (status IN ('active','deleted')),
  source_interaction_id TEXT,
  version               INTEGER NOT NULL DEFAULT 1,
  idempotency_key       TEXT UNIQUE,
  created_at            TEXT NOT NULL,
  updated_at            TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_health_records_day ON health_records(user_id, record_date, record_type);
CREATE INDEX IF NOT EXISTS idx_health_records_type ON health_records(user_id, record_type, record_date);

CREATE TABLE IF NOT EXISTS daily_health_summaries (
  id                TEXT PRIMARY KEY,
  user_id           TEXT NOT NULL REFERENCES users(id),
  summary_date      TEXT NOT NULL,
  sleep_hours       REAL,
  sleep_quality     INTEGER,
  energy_level      REAL,
  mood              TEXT,
  exercise_min      REAL,
  water_ml          REAL,
  screen_min        REAL,
  study_load_min    REAL,
  note              TEXT,
  record_count      INTEGER NOT NULL DEFAULT 0,
  source            TEXT NOT NULL DEFAULT 'user'
                    CHECK (source IN ('user','agent','demo','device')),
  version           INTEGER NOT NULL DEFAULT 1,
  created_at        TEXT NOT NULL,
  updated_at        TEXT NOT NULL,
  UNIQUE (user_id, summary_date)
);
CREATE INDEX IF NOT EXISTS idx_health_summary_day ON daily_health_summaries(user_id, summary_date);

CREATE TABLE IF NOT EXISTS energy_assessments (
  id              TEXT PRIMARY KEY,
  user_id         TEXT NOT NULL REFERENCES users(id),
  assessed_date   TEXT NOT NULL,
  assessed_at     TEXT NOT NULL,
  score           REAL,
  level           TEXT,
  level_label     TEXT,
  confidence      REAL NOT NULL DEFAULT 0,
  coverage        REAL NOT NULL DEFAULT 0,
  dimensions      TEXT,
  factors         TEXT,
  inputs          TEXT,
  suggestions     TEXT,
  rules_version   TEXT NOT NULL,
  note            TEXT,
  created_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_energy_assess_day ON energy_assessments(user_id, assessed_date, assessed_at);

CREATE TABLE IF NOT EXISTS health_preferences (
  id          TEXT PRIMARY KEY,
  user_id     TEXT NOT NULL REFERENCES users(id),
  key         TEXT NOT NULL,
  value       TEXT NOT NULL,
  status      TEXT NOT NULL DEFAULT 'confirmed'
              CHECK (status IN ('candidate','confirmed','revoked')),
  created_at  TEXT NOT NULL,
  updated_at  TEXT NOT NULL,
  UNIQUE (user_id, key)
);

-- ============ 数字宠物（Phase 3） ============
-- 设计：状态只由规则与真实生活数据推导，模型不能直接改数值。
-- pet_states 采用追加快照（最新一条即当前状态），状态历史天然保留。
CREATE TABLE IF NOT EXISTS pet_profiles (
  id            TEXT PRIMARY KEY,
  user_id       TEXT NOT NULL REFERENCES users(id),
  name          TEXT NOT NULL,
  species       TEXT NOT NULL DEFAULT '小井灵',
  personality   TEXT NOT NULL DEFAULT 'gentle'
                CHECK (personality IN ('gentle','lively','calm','tsundere')),
  color         TEXT,
  status        TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','archived')),
  version       INTEGER NOT NULL DEFAULT 1,
  created_at    TEXT NOT NULL,
  updated_at    TEXT NOT NULL,
  UNIQUE (user_id, name)
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_pet_one_active
  ON pet_profiles(user_id) WHERE status = 'active';

CREATE TABLE IF NOT EXISTS pet_states (
  id                TEXT PRIMARY KEY,
  pet_id            TEXT NOT NULL REFERENCES pet_profiles(id) ON DELETE CASCADE,
  state_date        TEXT NOT NULL,
  happiness         REAL NOT NULL DEFAULT 70 CHECK (happiness BETWEEN 0 AND 100),
  energy            REAL NOT NULL DEFAULT 70 CHECK (energy BETWEEN 0 AND 100),
  fatigue           REAL NOT NULL DEFAULT 20 CHECK (fatigue BETWEEN 0 AND 100),
  affection         REAL NOT NULL DEFAULT 20 CHECK (affection BETWEEN 0 AND 100),
  experience        INTEGER NOT NULL DEFAULT 0 CHECK (experience >= 0),
  growth_level      INTEGER NOT NULL DEFAULT 1 CHECK (growth_level >= 1),
  current_mood      TEXT NOT NULL DEFAULT 'calm',
  mood_label        TEXT,
  last_interaction_at TEXT,
  source            TEXT NOT NULL DEFAULT 'system',
  context           TEXT,
  recorded_at       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_pet_states_latest ON pet_states(pet_id, recorded_at DESC);
CREATE INDEX IF NOT EXISTS idx_pet_states_day ON pet_states(pet_id, state_date);

CREATE TABLE IF NOT EXISTS pet_growth_events (
  id                  TEXT PRIMARY KEY,
  pet_id              TEXT NOT NULL REFERENCES pet_profiles(id) ON DELETE CASCADE,
  event_type          TEXT NOT NULL
                      CHECK (event_type IN ('task_completed','goal_milestone','interaction','care','milestone')),
  source_type         TEXT NOT NULL CHECK (source_type IN ('task','goal','interaction','health','system')),
  source_id           TEXT,
  source_key          TEXT NOT NULL,
  experience          INTEGER NOT NULL DEFAULT 0,
  growth_level_before INTEGER NOT NULL DEFAULT 1,
  growth_level_after  INTEGER NOT NULL DEFAULT 1,
  title               TEXT,
  detail              TEXT,
  occurred_at         TEXT NOT NULL,
  created_at          TEXT NOT NULL,
  UNIQUE (pet_id, source_key)
);
CREATE INDEX IF NOT EXISTS idx_pet_growth_time ON pet_growth_events(pet_id, occurred_at DESC);

CREATE TABLE IF NOT EXISTS pet_interactions (
  id                  TEXT PRIMARY KEY,
  pet_id              TEXT NOT NULL REFERENCES pet_profiles(id) ON DELETE CASCADE,
  interaction_type    TEXT NOT NULL
                      CHECK (interaction_type IN ('pet','talk','play','feed','rest','comfort')),
  channel             TEXT NOT NULL DEFAULT 'web' CHECK (channel IN ('web','agent','system')),
  message             TEXT,
  reply               TEXT NOT NULL,
  mood_before         TEXT,
  mood_after          TEXT,
  happiness_delta     REAL NOT NULL DEFAULT 0,
  energy_delta        REAL NOT NULL DEFAULT 0,
  fatigue_delta       REAL NOT NULL DEFAULT 0,
  affection_delta     REAL NOT NULL DEFAULT 0,
  xp_granted          INTEGER NOT NULL DEFAULT 0,
  context             TEXT,
  created_at          TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_pet_interactions_time ON pet_interactions(pet_id, created_at DESC);

CREATE TABLE IF NOT EXISTS pet_preferences (
  id          TEXT PRIMARY KEY,
  pet_id      TEXT NOT NULL REFERENCES pet_profiles(id) ON DELETE CASCADE,
  key         TEXT NOT NULL,
  value       TEXT NOT NULL,
  status      TEXT NOT NULL DEFAULT 'confirmed'
              CHECK (status IN ('confirmed','revoked')),
  created_at  TEXT NOT NULL,
  updated_at  TEXT NOT NULL,
  UNIQUE (pet_id, key)
);

CREATE TABLE IF NOT EXISTS pet_behavior_events (
  id          TEXT PRIMARY KEY,
  pet_id      TEXT NOT NULL REFERENCES pet_profiles(id) ON DELETE CASCADE,
  event_type  TEXT NOT NULL
              CHECK (event_type IN ('suggestion_shown','suggestion_accepted','suggestion_rejected',
                                    'cooldown_skipped','deduped','disabled')),
  trigger_key TEXT,
  kind        TEXT,
  payload     TEXT,
  created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_pet_behavior_time ON pet_behavior_events(pet_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_pet_behavior_key ON pet_behavior_events(pet_id, trigger_key);

CREATE TABLE IF NOT EXISTS pet_memories (
  id          TEXT PRIMARY KEY,
  pet_id      TEXT NOT NULL REFERENCES pet_profiles(id) ON DELETE CASCADE,
  kind        TEXT NOT NULL
              CHECK (kind IN ('bond','care','habit','milestone','preference')),
  key         TEXT NOT NULL,
  content     TEXT NOT NULL,
  source_type TEXT NOT NULL CHECK (source_type IN ('interaction','growth','health','system')),
  source_ref  TEXT,
  confidence  REAL NOT NULL DEFAULT 0.8 CHECK (confidence BETWEEN 0 AND 1),
  status      TEXT NOT NULL DEFAULT 'confirmed' CHECK (status IN ('candidate','confirmed')),
  sensitivity TEXT NOT NULL DEFAULT 'normal' CHECK (sensitivity IN ('normal','sensitive')),
  created_at  TEXT NOT NULL,
  updated_at  TEXT NOT NULL,
  UNIQUE (pet_id, key)
);
CREATE INDEX IF NOT EXISTS idx_pet_memories_kind ON pet_memories(pet_id, kind, created_at DESC);

-- 外观是「用户选择」，与宠物状态/成长分开存，避免刷新状态时被覆盖。
-- appearance_seed 一旦生成就稳定复用；只有用户主动换轮廓才会改变。
CREATE TABLE IF NOT EXISTS pet_appearances (
  pet_id            TEXT PRIMARY KEY REFERENCES pet_profiles(id) ON DELETE CASCADE,
  generator_version INTEGER NOT NULL DEFAULT 1 CHECK (generator_version >= 1),
  appearance_seed   TEXT NOT NULL,
  shape_type        TEXT NOT NULL DEFAULT 'random'
                    CHECK (shape_type IN ('random','circle','pebble','buddy','star')),
  cat_type          TEXT NOT NULL DEFAULT 'black',
  body_color        TEXT NOT NULL DEFAULT '#DDD5F5',
  motion_enabled    INTEGER NOT NULL DEFAULT 1 CHECK (motion_enabled IN (0,1)),
  created_at        TEXT NOT NULL,
  updated_at        TEXT NOT NULL
);

-- ============ 网页端独立 Agent 会话（不经过 DeepWorks/opencode） ============
CREATE TABLE IF NOT EXISTS chat_sessions (
  id          TEXT PRIMARY KEY,
  user_id     TEXT NOT NULL REFERENCES users(id),
  title       TEXT,
  engine      TEXT NOT NULL DEFAULT 'local',
  created_at  TEXT NOT NULL,
  updated_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_chat_sessions_time ON chat_sessions(updated_at DESC);

CREATE TABLE IF NOT EXISTS chat_messages (
  id          TEXT PRIMARY KEY,
  session_id  TEXT NOT NULL REFERENCES chat_sessions(id) ON DELETE CASCADE,
  role        TEXT NOT NULL CHECK (role IN ('user','assistant','system')),
  content     TEXT NOT NULL,
  meta        TEXT,                     -- JSON: 工具调用轨迹等
  created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_chat_messages_session ON chat_messages(session_id, created_at);
