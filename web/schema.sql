PRAGMA foreign_keys = ON;

-- USERS TABLE
CREATE TABLE IF NOT EXISTS users (
    net_id TEXT PRIMARY KEY,
    first_name TEXT NOT NULL,
    last_name TEXT NOT NULL,
    email TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('student', 'faculty'))
);

-- STUDENTS TABLE
CREATE TABLE IF NOT EXISTS students (
    net_id TEXT PRIMARY KEY,
    class_year INTEGER CHECK (class_year BETWEEN 1900 AND 2100),
    academic_standing TEXT CHECK (academic_standing IN ('Freshman','Sophomore','Junior','Senior','Masters')),
    major TEXT,
    resume_data BLOB,
    resume_filename TEXT,
    resume_uploaded_at DATETIME,
    FOREIGN KEY (net_id) REFERENCES users(net_id) ON DELETE CASCADE
);

-- FACULTY TABLE
CREATE TABLE IF NOT EXISTS faculty (
    net_id TEXT PRIMARY KEY,
    department TEXT,
    FOREIGN KEY (net_id) REFERENCES users(net_id) ON DELETE CASCADE
);

-- LABS TABLE 
CREATE TABLE IF NOT EXISTS labs (
    lab_num        INTEGER PRIMARY KEY AUTOINCREMENT,
    lab_name       TEXT NOT NULL,
    description    TEXT,
    website        TEXT,
    location        TEXT,
    faculty_net_id TEXT NOT NULL UNIQUE,
    FOREIGN KEY (faculty_net_id) REFERENCES faculty(net_id) ON DELETE CASCADE
);

-- FELLOWSHIPS TABLE
CREATE TABLE IF NOT EXISTS fellowships (
    fellowship_id INTEGER PRIMARY KEY AUTOINCREMENT,
    lab_num INTEGER,
    name TEXT NOT NULL,
    class_years TEXT,
    minimum_standing_rank INTEGER NOT NULL DEFAULT 1 CHECK (minimum_standing_rank BETWEEN 1 AND 5),
    description TEXT,
    deadline TEXT,
    stipend INTEGER,
    capacity INTEGER DEFAULT 1,
    FOREIGN KEY (lab_num) REFERENCES labs(lab_num) ON DELETE SET NULL
);

-- Saved Fellowships
CREATE TABLE saved_fellowships (
    student_net_id TEXT NOT NULL,
    fellowship_id INTEGER NOT NULL,
    saved_at DATETIME DEFAULT (CURRENT_TIMESTAMP),
    PRIMARY KEY (student_net_id, fellowship_id),
    FOREIGN KEY (student_net_id) REFERENCES students(net_id) ON DELETE CASCADE,
    FOREIGN KEY (fellowship_id) REFERENCES fellowships(fellowship_id) ON DELETE CASCADE
);

-- APPLICATIONS TABLE
CREATE TABLE IF NOT EXISTS applications (
    application_id INTEGER PRIMARY KEY AUTOINCREMENT,
    fellowship_id INTEGER NOT NULL,
    student_net_id TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'applied' CHECK (status IN ('applied','accepted','rejected')),
    applied_at DATETIME NOT NULL DEFAULT (CURRENT_TIMESTAMP),
    questions TEXT,
    FOREIGN KEY (fellowship_id) REFERENCES fellowships(fellowship_id) ON DELETE CASCADE,
    FOREIGN KEY (student_net_id) REFERENCES students(net_id) ON DELETE CASCADE,
    UNIQUE (fellowship_id, student_net_id)
);

-- One private conversation per application. Existing databases create this
-- table on first messaging request via database._ensure_message_table.
CREATE TABLE IF NOT EXISTS application_messages (
    message_id INTEGER PRIMARY KEY AUTOINCREMENT,
    application_id INTEGER NOT NULL,
    sender_net_id TEXT NOT NULL,
    recipient_net_id TEXT NOT NULL,
    body TEXT NOT NULL CHECK (length(body) BETWEEN 1 AND 5000),
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    email_status TEXT NOT NULL DEFAULT 'pending'
        CHECK (email_status IN ('pending', 'sending', 'sent', 'failed', 'skipped')),
    email_claimed_at INTEGER,
    FOREIGN KEY (application_id) REFERENCES applications(application_id) ON DELETE CASCADE,
    FOREIGN KEY (sender_net_id) REFERENCES users(net_id),
    FOREIGN KEY (recipient_net_id) REFERENCES users(net_id)
);

CREATE INDEX IF NOT EXISTS idx_application_messages_thread
    ON application_messages(application_id, message_id);

CREATE TABLE password_resets (
    email TEXT NOT NULL,
    token TEXT NOT NULL,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP
);

-- Persistent AI outputs and per-user request accounting.
CREATE TABLE IF NOT EXISTS ai_result_cache (
    cache_key TEXT PRIMARY KEY,
    operation TEXT NOT NULL,
    user_net_id TEXT NOT NULL,
    result_json TEXT NOT NULL,
    created_at INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_ai_cache_user_operation
    ON ai_result_cache(user_net_id, operation);

CREATE TABLE IF NOT EXISTS ai_rate_events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_net_id TEXT NOT NULL,
    operation TEXT NOT NULL,
    created_at INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_ai_rate_user_operation_time
    ON ai_rate_events(user_net_id, operation, created_at);

CREATE TABLE IF NOT EXISTS genai_description_comparisons (
    comparison_id TEXT PRIMARY KEY,
    faculty_net_id TEXT NOT NULL,
    approach_a TEXT NOT NULL,
    approach_b TEXT NOT NULL,
    description_a TEXT NOT NULL,
    description_b TEXT NOT NULL,
    preferred TEXT,
    created_at INTEGER NOT NULL,
    voted_at INTEGER
);

CREATE INDEX IF NOT EXISTS idx_genai_comparison_faculty
    ON genai_description_comparisons(faculty_net_id, created_at DESC);
