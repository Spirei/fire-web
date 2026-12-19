-- Staff edits are independent of the owner's message history, activity cursor and reply limit.
ALTER TABLE feedback_tickets
  ADD COLUMN priority text NOT NULL DEFAULT 'normal' CHECK (priority IN ('low','normal','high')),
  ADD COLUMN internal_note text NOT NULL DEFAULT '' CHECK (length(internal_note) <= 2000),
  ADD COLUMN staff_revision bigint NOT NULL DEFAULT 1;
CREATE INDEX feedback_queue ON feedback_tickets(status, activity DESC);
CREATE TABLE feedback_staff_receipts (
  actor text NOT NULL,
  request_id uuid NOT NULL,
  ticket bigint NOT NULL REFERENCES feedback_tickets(id) ON DELETE CASCADE,
  fingerprint text NOT NULL,
  PRIMARY KEY (actor, request_id)
);
CREATE INDEX feedback_staff_ticket ON feedback_staff_receipts(ticket);
