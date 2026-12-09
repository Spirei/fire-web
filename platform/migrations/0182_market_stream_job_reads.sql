-- Both failure lookup and recovery proof are scoped to this owner's stream.
CREATE INDEX market_data_jobs_stream_lookup ON market_data_jobs(owner_id,stream_id,task_id);
CREATE INDEX market_data_jobs_observed_stream ON market_data_jobs(owner_id,stream_id,task_id)
 INCLUDE(page_count) WHERE state='observed';
