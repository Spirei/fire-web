-- Acknowledgements apply only to the support message the owner actually opened.
ALTER TABLE feedback_tickets ADD COLUMN unread_reply bigint;
UPDATE feedback_tickets AS t SET unread_reply = (
  SELECT max(m.id) FROM feedback_messages AS m WHERE m.ticket=t.id AND m.support
) WHERE t.status IN ('answered','resolved');
CREATE INDEX feedback_owner_unread ON feedback_tickets(owner_id) WHERE unread_reply IS NOT NULL;
