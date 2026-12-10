-- Recovery checks need the timestamp of the last page within the published
-- checkpoint. Keep that timestamp with its lookup key to avoid loading the
-- heap page for every historical job. The unique task/page constraint stays.
CREATE INDEX market_source_pages_checkpoint_time
 ON market_source_pages(task_id,page_number DESC) INCLUDE(observed_at);
