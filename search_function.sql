-- Create semantic search function for interviews table
-- This function searches for similar experts using pgvector embeddings

CREATE OR REPLACE FUNCTION search_interviews(
    query_embedding vector(512),
    similarity_threshold float DEFAULT 0.4,
    match_count int DEFAULT 5
)
RETURNS TABLE (
    interview_id text,
    expert_name text,
    expert_organization text,
    expert_title text,
    functions_tier_1 text[],
    commodity_l2 text[],
    company_names text[],
    similarity float
) AS $$
BEGIN
    RETURN QUERY
    SELECT
        i.interview_id,
        i.expert_name,
        i.expert_organization,
        i.expert_title,
        i.functions_tier_1,
        i.commodity_l2,
        i.company_names,
        (1 - (i.embedding <=> query_embedding))::float as similarity
    FROM interviews i
    WHERE i.embedding IS NOT NULL
        AND (1 - (i.embedding <=> query_embedding)) > similarity_threshold
    ORDER BY i.embedding <=> query_embedding
    LIMIT match_count;
END;
$$ LANGUAGE plpgsql;

-- Create index for faster similarity searches (if not exists)
CREATE INDEX IF NOT EXISTS idx_interviews_embedding
ON interviews USING ivfflat (embedding vector_cosine_ops)
WITH (lists = 100);

-- Grant permissions (adjust role as needed)
GRANT EXECUTE ON FUNCTION search_interviews TO anon, authenticated;
