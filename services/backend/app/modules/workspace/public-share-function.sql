-- 交给主代理审查后纳入迁移；本文件不执行数据库变更。
-- 函数所有者必须能在RLS下检查三个表的限定字段；运行角色仅获得函数EXECUTE，
-- 不获得匿名全表读取能力。部署时REVOKE ALL ON FUNCTION ... FROM PUBLIC，
-- 然后GRANT EXECUTE给应用角色；不要直接以默认PUBLIC EXECUTE发布。
-- 将public替换成主迁移实际schema，使用固定search_path防止对象名劫持。
CREATE OR REPLACE FUNCTION public.qxb_public_share(share_digest text)
RETURNS jsonb
LANGUAGE sql
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
  SELECT jsonb_build_object(
    'messages', (
      SELECT jsonb_agg(jsonb_build_object('role', item.value->>'role', 'content', item.value->>'content') ORDER BY item.ordinality)
      FROM jsonb_array_elements(s.data::jsonb->'messages') WITH ORDINALITY AS item(value, ordinality)
    ),
    'expires_at', s.data::jsonb->>'expires_at'
  )
  FROM public.workspace_share s
  JOIN public.workspace_conversation c
    ON c.id = s.data::jsonb->>'conversation_id'
    AND c.tenant_id = s.tenant_id AND c.owner_id = s.owner_id
    AND c.status = 'active'
  WHERE share_digest = current_setting('qxb.share', true)
    AND s.token_hash = share_digest AND s.status = 'active'
    AND (s.data::jsonb->>'expires_at')::timestamptz > CURRENT_TIMESTAMP
    AND jsonb_array_length(s.data::jsonb->'messages') BETWEEN 1 AND 100
    AND NOT EXISTS (
      SELECT 1
      FROM jsonb_array_elements(s.data::jsonb->'messages') AS selected(value)
      WHERE NOT EXISTS (
        SELECT 1 FROM public.workspace_message m
        WHERE m.id = selected.value->>'id'
          AND m.tenant_id = s.tenant_id AND m.owner_id = s.owner_id
          AND m.conversation_id = c.id AND m.status = 'active'
      )
    )
  LIMIT 1;
$$;
REVOKE ALL ON FUNCTION public.qxb_public_share(text) FROM PUBLIC;
