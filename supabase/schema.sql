-- ============================================================================
-- SurfSnap Sorter (冲浪课程智能分片助手) - Supabase / MemFire Cloud 生产环境数据库脚本
-- 用途：微信公众号 6 位动态码登录 + 设备指纹限绑 + 兑换码(CDKey)原子核销 + 防爆破限流
-- 使用方法：复制本文件全部内容，粘贴到 Supabase 控制台 -> SQL Editor -> 点击 Run 即可！
-- ============================================================================

create extension if not exists pgcrypto;

-- 1. 用户主表
create table if not exists public.app_users (
    id bigserial primary key,
    wechat_openid text not null unique,
    nickname text not null,
    vip_expire_at timestamptz,
    ai_credits integer not null default 0,
    max_devices integer not null default 2,
    is_banned boolean not null default false,
    session_token text not null default '',
    created_at timestamptz not null default now()
);

-- 2. 设备硬件指纹绑定表（防止 1 个账号全冲浪店 10 台电脑共用）
create table if not exists public.app_user_devices (
    id bigserial primary key,
    user_id bigint not null references public.app_users(id) on delete cascade,
    machine_id text not null,
    device_name text not null default '',
    last_active_at timestamptz not null default now(),
    unique (user_id, machine_id)
);

-- 3. 微信公众号 6 位动态登录验证码表（5 分钟有效，用完即焚）
create table if not exists public.app_login_codes (
    id bigserial primary key,
    code text not null unique,
    wechat_openid text not null,
    expire_at timestamptz not null,
    used boolean not null default false,
    created_at timestamptz not null default now()
);

-- 4. 兑换码 (CDKey) 表
create table if not exists public.app_redeem_codes (
    id bigserial primary key,
    code text not null unique,
    batch_tag text not null default '',
    plan_name text not null default '冲浪旺季月卡',
    add_days integer not null default 30,
    add_credits integer not null default 0,
    status smallint not null default 0, -- 0=未兑换, 1=已核销, 2=已作废
    used_by_user_id bigint references public.app_users(id),
    used_at timestamptz,
    created_at timestamptz not null default now()
);

-- 5. 防暴力穷举限流表（连续输错 5 次锁定机器码 15 分钟）
create table if not exists public.app_rate_limits (
    machine_id text primary key,
    fail_count integer not null default 0,
    locked_until timestamptz
);

-- 开启全部表的行级安全 (RLS) 且不开放任何公开读写策略，杜绝客户端 Anon Key 直接查表偷卡密！
alter table public.app_users enable row level security;
alter table public.app_user_devices enable row level security;
alter table public.app_login_codes enable row level security;
alter table public.app_redeem_codes enable row level security;
alter table public.app_rate_limits enable row level security;

-- ============================================================================
-- 内部辅助函数：组装返回给客户端的标准账号与已绑设备快照
-- ============================================================================
create or replace function public._build_user_payload(p_user_id bigint)
returns jsonb
language plpgsql
security definer
set search_path = public
as $$
declare
    v_user public.app_users%rowtype;
    v_devs jsonb;
begin
    select * into v_user from public.app_users where id = p_user_id;
    select coalesce(
        jsonb_agg(
            jsonb_build_object(
                'machine_id', d.machine_id,
                'device_name', d.device_name,
                'last_active_at', extract(epoch from d.last_active_at)
            ) order by d.last_active_at desc
        ),
        '[]'::jsonb
    ) into v_devs
    from public.app_user_devices d
    where d.user_id = p_user_id;

    return jsonb_build_object(
        'ok', true,
        'user_id', v_user.id::text,
        'nickname', v_user.nickname,
        'session_token', v_user.session_token,
        'vip_expire_at', coalesce(extract(epoch from v_user.vip_expire_at), 0),
        'ai_credits', v_user.ai_credits,
        'max_devices', v_user.max_devices,
        'bound_devices', v_devs
    );
end;
$$;

-- ============================================================================
-- 客户端 RPC 1：校验公众号 6 位验证码登录并绑定设备
-- ============================================================================
create or replace function public.verify_wechat_login_code(
    p_code text,
    p_machine_id text,
    p_device_name text default ''
)
returns jsonb
language plpgsql
security definer
set search_path = public
as $$
declare
    v_limit public.app_rate_limits%rowtype;
    v_code_row public.app_login_codes%rowtype;
    v_user public.app_users%rowtype;
    v_dev_cnt integer;
    v_already_bound boolean;
    v_token text;
    v_new_fails integer;
begin
    select * into v_limit from public.app_rate_limits where machine_id = p_machine_id;
    if found and v_limit.locked_until is not null and v_limit.locked_until > now() then
        return jsonb_build_object('ok', false, 'error', '连续输错次数过多，已触发安全保护，请 15 分钟后再试');
    end if;

    select * into v_code_row
      from public.app_login_codes
     where code = trim(p_code) and used = false
     for update;

    if not found or v_code_row.expire_at < now() then
        v_new_fails := coalesce(v_limit.fail_count, 0) + 1;
        insert into public.app_rate_limits (machine_id, fail_count, locked_until)
        values (
            p_machine_id,
            case when v_new_fails >= 5 then 0 else v_new_fails end,
            case when v_new_fails >= 5 then now() + interval '15 minutes' else null end
        )
        on conflict (machine_id) do update
           set fail_count = excluded.fail_count,
               locked_until = excluded.locked_until;
        return jsonb_build_object('ok', false, 'error', '验证码无效或已过期（5分钟有效），请在公众号重新发送『登录』获取');
    end if;

    delete from public.app_rate_limits where machine_id = p_machine_id;
    update public.app_login_codes set used = true where id = v_code_row.id;

    v_token := replace(gen_random_uuid()::text, '-', '') || replace(gen_random_uuid()::text, '-', '');
    select * into v_user from public.app_users where wechat_openid = v_code_row.wechat_openid for update;

    if not found then
        insert into public.app_users (wechat_openid, nickname, session_token)
        values (
            v_code_row.wechat_openid,
            '冲浪摄影师_' || upper(substr(md5(v_code_row.wechat_openid), 1, 5)),
            v_token
        )
        returning * into v_user;
    else
        if v_user.is_banned then
            return jsonb_build_object('ok', false, 'error', '该账号已被冻结，请联系客服');
        end if;
        update public.app_users set session_token = v_token where id = v_user.id returning * into v_user;
    end if;

    select exists(
        select 1 from public.app_user_devices where user_id = v_user.id and machine_id = p_machine_id
    ) into v_already_bound;

    select count(*) into v_dev_cnt from public.app_user_devices where user_id = v_user.id;
    if not v_already_bound and v_dev_cnt >= v_user.max_devices then
        return jsonb_build_object('ok', false, 'error', format('该账号已绑满 %s 台设备，请先在旧电脑上解绑后再登录', v_user.max_devices));
    end if;

    insert into public.app_user_devices (user_id, machine_id, device_name, last_active_at)
    values (v_user.id, p_machine_id, coalesce(p_device_name, ''), now())
    on conflict (user_id, machine_id) do update
       set device_name = excluded.device_name,
           last_active_at = now();

    return public._build_user_payload(v_user.id);
end;
$$;

-- ============================================================================
-- 客户端 RPC 2：联网刷新账号状态与离线票据续期
-- ============================================================================
create or replace function public.get_account_status(
    p_session_token text,
    p_machine_id text
)
returns jsonb
language plpgsql
security definer
set search_path = public
as $$
declare
    v_user public.app_users%rowtype;
    v_bound boolean;
begin
    select * into v_user from public.app_users where session_token = p_session_token;
    if not found or p_session_token = '' then
        return jsonb_build_object('ok', false, 'error', '登录状态已失效，请重新登录');
    end if;
    if v_user.is_banned then
        return jsonb_build_object('ok', false, 'error', '该账号已被冻结');
    end if;

    select exists(
        select 1 from public.app_user_devices where user_id = v_user.id and machine_id = p_machine_id
    ) into v_bound;
    if not v_bound then
        return jsonb_build_object('ok', false, 'error', '当前电脑已从该账号解绑，请重新登录');
    end if;

    update public.app_user_devices
       set last_active_at = now()
     where user_id = v_user.id and machine_id = p_machine_id;

    return public._build_user_payload(v_user.id);
end;
$$;

-- ============================================================================
-- 客户端 RPC 3：单事务原子核销兑换码 (行级锁防并发一码多刷)
-- ============================================================================
create or replace function public.redeem_cdkey(
    p_session_token text,
    p_machine_id text,
    p_cdkey text
)
returns jsonb
language plpgsql
security definer
set search_path = public
as $$
declare
    v_limit public.app_rate_limits%rowtype;
    v_user public.app_users%rowtype;
    v_code public.app_redeem_codes%rowtype;
    v_base_exp timestamptz;
    v_new_exp timestamptz;
    v_new_fails integer;
    v_payload jsonb;
begin
    select * into v_limit from public.app_rate_limits where machine_id = p_machine_id;
    if found and v_limit.locked_until is not null and v_limit.locked_until > now() then
        return jsonb_build_object('ok', false, 'error', '连续输错次数过多，已锁定 15 分钟');
    end if;

    select * into v_user from public.app_users where session_token = p_session_token for update;
    if not found or p_session_token = '' then
        return jsonb_build_object('ok', false, 'error', '请先登录账号后再兑换卡密');
    end if;
    if v_user.is_banned then
        return jsonb_build_object('ok', false, 'error', '该账号已被冻结');
    end if;

    select * into v_code
      from public.app_redeem_codes
     where code = upper(trim(p_cdkey))
     for update;

    if not found then
        v_new_fails := coalesce(v_limit.fail_count, 0) + 1;
        insert into public.app_rate_limits (machine_id, fail_count, locked_until)
        values (
            p_machine_id,
            case when v_new_fails >= 5 then 0 else v_new_fails end,
            case when v_new_fails >= 5 then now() + interval '15 minutes' else null end
        )
        on conflict (machine_id) do update
           set fail_count = excluded.fail_count,
               locked_until = excluded.locked_until;
        return jsonb_build_object('ok', false, 'error', '兑换码不存在，请检查拼写是否正确');
    end if;

    if v_code.status = 1 then
        return jsonb_build_object('ok', false, 'error', '该兑换码已被核销使用过，无法重复兑换');
    elsif v_code.status <> 0 then
        return jsonb_build_object('ok', false, 'error', '该兑换码已被冻结作废');
    end if;

    delete from public.app_rate_limits where machine_id = p_machine_id;

    update public.app_redeem_codes
       set status = 1,
           used_by_user_id = v_user.id,
           used_at = now()
     where id = v_code.id and status = 0;

    v_base_exp := greatest(coalesce(v_user.vip_expire_at, now()), now());
    v_new_exp := case when v_code.add_days > 0 then v_base_exp + make_interval(days => v_code.add_days) else v_user.vip_expire_at end;

    update public.app_users
       set vip_expire_at = v_new_exp,
           ai_credits = ai_credits + v_code.add_credits
     where id = v_user.id;

    v_payload := public._build_user_payload(v_user.id);
    return v_payload || jsonb_build_object(
        'redeem_summary',
        format('🎉 成功激活【%s】（+%s天会员，+%s点云端AI额度）！', v_code.plan_name, v_code.add_days, v_code.add_credits)
    );
end;
$$;

-- ============================================================================
-- 客户端 RPC 4：解绑旧电脑设备
-- ============================================================================
create or replace function public.unbind_user_device(
    p_session_token text,
    p_target_machine_id text
)
returns jsonb
language plpgsql
security definer
set search_path = public
as $$
declare
    v_user public.app_users%rowtype;
begin
    select * into v_user from public.app_users where session_token = p_session_token;
    if not found or p_session_token = '' then
        return jsonb_build_object('ok', false, 'error', '登录已失效');
    end if;

    delete from public.app_user_devices
     where user_id = v_user.id and machine_id = p_target_machine_id;

    return public._build_user_payload(v_user.id);
end;
$$;

-- ============================================================================
-- 客户端 RPC 5：海外/通用 Email 验证码登录绑定（读取 Supabase Auth 验签后的 JWT 邮箱）
-- ============================================================================
create or replace function public.bind_email_auth_user(
    p_machine_id text,
    p_device_name text default ''
)
returns jsonb
language plpgsql
security definer
set search_path = public
as $$
declare
    v_email text;
    v_account_key text;
    v_user public.app_users%rowtype;
    v_dev_cnt integer;
    v_already_bound boolean;
    v_token text;
begin
    v_email := lower(trim(coalesce(auth.jwt() ->> 'email', '')));
    if v_email = '' then
        return jsonb_build_object('ok', false, 'error', 'Invalid or expired email verification session');
    end if;

    v_account_key := 'email:' || v_email;
    v_token := replace(gen_random_uuid()::text, '-', '') || replace(gen_random_uuid()::text, '-', '');

    select * into v_user from public.app_users where wechat_openid = v_account_key for update;
    if not found then
        insert into public.app_users (wechat_openid, nickname, session_token)
        values (
            v_account_key,
            'Surfer_' || substr(split_part(v_email, '@', 1), 1, 16),
            v_token
        )
        returning * into v_user;
    else
        if v_user.is_banned then
            return jsonb_build_object('ok', false, 'error', 'Account suspended / 该账号已被冻结');
        end if;
        update public.app_users set session_token = v_token where id = v_user.id returning * into v_user;
    end if;

    select exists(
        select 1 from public.app_user_devices where user_id = v_user.id and machine_id = p_machine_id
    ) into v_already_bound;

    select count(*) into v_dev_cnt from public.app_user_devices where user_id = v_user.id;
    if not v_already_bound and v_dev_cnt >= v_user.max_devices then
        return jsonb_build_object(
            'ok',
            false,
            'error',
            format('Device limit reached (%s PCs). Please unbind an old device first / 已绑满 %s 台设备，请先解绑旧设备', v_user.max_devices, v_user.max_devices)
        );
    end if;

    insert into public.app_user_devices (user_id, machine_id, device_name, last_active_at)
    values (v_user.id, p_machine_id, coalesce(p_device_name, ''), now())
    on conflict (user_id, machine_id) do update
       set device_name = excluded.device_name,
           last_active_at = now();

    return public._build_user_payload(v_user.id);
end;
$$;

-- ============================================================================
-- 仅限服务端 Service Role 调用的内部接口（公众号发码 + 作者后台批量产卡）
-- ============================================================================
create or replace function public.issue_wechat_login_code(p_openid text)
returns text
language plpgsql
security definer
set search_path = public
as $$
declare
    v_code text;
    i integer;
begin
    -- 权限已由底部 REVOKE EXECUTE FROM public, anon, authenticated; GRANT TO service_role 严格锁定
    delete from public.app_login_codes where expire_at < now();

    for i in 1..10 loop
        v_code := lpad((floor(random() * 900000) + 100000)::int::text, 6, '0');
        exit when not exists(select 1 from public.app_login_codes where code = v_code);
    end loop;

    insert into public.app_login_codes (code, wechat_openid, expire_at, used)
    values (v_code, trim(p_openid), now() + interval '5 minutes', false);

    return v_code;
end;
$$;

create or replace function public.admin_insert_cdkeys(
    p_codes text[],
    p_batch_tag text,
    p_plan_name text,
    p_add_days integer,
    p_add_credits integer
)
returns jsonb
language plpgsql
security definer
set search_path = public
as $$
declare
    v_c text;
    v_inserted integer := 0;
begin
    -- 权限已由底部 REVOKE EXECUTE FROM public, anon, authenticated; GRANT TO service_role 严格锁定
    foreach v_c in array p_codes loop
        insert into public.app_redeem_codes (code, batch_tag, plan_name, add_days, add_credits, status)
        values (upper(trim(v_c)), p_batch_tag, p_plan_name, p_add_days, p_add_credits, 0)
        on conflict (code) do nothing;
        v_inserted := v_inserted + 1;
    end loop;

    return jsonb_build_object('ok', true, 'inserted', v_inserted);
end;
$$;

create or replace function public.admin_dashboard_overview()
returns jsonb
language plpgsql
security definer
set search_path = public
as $$
declare
    v_codes jsonb;
    v_users jsonb;
begin
    -- 权限已由底部 REVOKE EXECUTE FROM public, anon, authenticated; GRANT TO service_role 严格锁定
    select coalesce(jsonb_agg(row_to_json(t)), '[]'::jsonb) into v_codes
    from (
        select c.id, c.code, c.batch_tag, c.plan_name, c.add_days, c.add_credits, c.status,
               coalesce(u.nickname, '') as used_by_nickname,
               coalesce(to_char(c.used_at at time zone 'Asia/Shanghai', 'MM-DD HH24:MI'), '') as used_str,
               to_char(c.created_at at time zone 'Asia/Shanghai', 'MM-DD HH24:MI') as created_str
          from public.app_redeem_codes c
          left join public.app_users u on u.id = c.used_by_user_id
         order by c.id desc limit 200
    ) t;

    select coalesce(jsonb_agg(row_to_json(u_t)), '[]'::jsonb) into v_users
    from (
        select id, nickname, wechat_openid,
               (vip_expire_at is not null and vip_expire_at > now()) as is_vip,
               coalesce(to_char(vip_expire_at at time zone 'Asia/Shanghai', 'YYYY-MM-DD HH24:MI'), '未开通') as vip_expire_str,
               ai_credits, max_devices, is_banned,
               to_char(created_at at time zone 'Asia/Shanghai', 'YYYY-MM-DD HH24:MI') as created_str
          from public.app_users
         order by id desc limit 100
    ) u_t;

    return jsonb_build_object(
        'ok', true,
        'stats', jsonb_build_object(
            'total_users', (select count(*) from public.app_users),
            'vip_users', (select count(*) from public.app_users where vip_expire_at > now()),
            'unused_codes', (select count(*) from public.app_redeem_codes where status = 0),
            'used_codes', (select count(*) from public.app_redeem_codes where status = 1)
        ),
        'codes', v_codes,
        'users', v_users
    );
end;
$$;

-- 收紧函数执行权限
revoke execute on function public._build_user_payload(bigint) from public, anon, authenticated;
revoke execute on function public.issue_wechat_login_code(text) from public, anon, authenticated;
revoke execute on function public.admin_insert_cdkeys(text[], text, text, integer, integer) from public, anon, authenticated;
revoke execute on function public.admin_dashboard_overview() from public, anon, authenticated;

grant execute on function public.verify_wechat_login_code(text, text, text) to anon, authenticated, service_role;
grant execute on function public.bind_email_auth_user(text, text) to authenticated, service_role;
grant execute on function public.get_account_status(text, text) to anon, authenticated, service_role;
grant execute on function public.redeem_cdkey(text, text, text) to anon, authenticated, service_role;
grant execute on function public.unbind_user_device(text, text) to anon, authenticated, service_role;
grant execute on function public.issue_wechat_login_code(text) to service_role;
grant execute on function public.admin_insert_cdkeys(text[], text, text, integer, integer) to service_role;
grant execute on function public.admin_dashboard_overview() to service_role;
