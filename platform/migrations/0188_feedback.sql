CREATE SEQUENCE feedback_activity;
CREATE TABLE feedback_tickets (
 id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 owner_id text NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 kind text NOT NULL CHECK(kind IN ('issue','idea')),
 status text NOT NULL CHECK(status IN ('open','answered','resolved')),
 summary text NOT NULL,
 device jsonb,
 activity bigint NOT NULL DEFAULT nextval('feedback_activity'),
 created timestamptz NOT NULL DEFAULT clock_timestamp(),
 revision integer NOT NULL DEFAULT 1,
 updated timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE UNIQUE INDEX feedback_recent ON feedback_tickets(activity DESC);
CREATE INDEX feedback_owner ON feedback_tickets(owner_id,activity DESC);
CREATE INDEX feedback_quota ON feedback_tickets(owner_id,created);
CREATE TABLE feedback_messages (
 id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 ticket bigint NOT NULL REFERENCES feedback_tickets(id) ON DELETE CASCADE,
 actor text NOT NULL, support boolean NOT NULL, request_id uuid NOT NULL,
 fingerprint text NOT NULL, content text NOT NULL, created timestamptz NOT NULL DEFAULT clock_timestamp(),
 UNIQUE(actor,support,request_id)
);
CREATE INDEX feedback_thread ON feedback_messages(ticket,id);
CREATE TABLE feedback_media (
 id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 ticket bigint NOT NULL REFERENCES feedback_tickets(id) ON DELETE CASCADE,
 extension text NOT NULL, payload bytea NOT NULL
);
CREATE INDEX feedback_attachments ON feedback_media(ticket);
