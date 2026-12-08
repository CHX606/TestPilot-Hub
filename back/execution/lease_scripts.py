"""Atomic account lease operations for Redis."""

ACQUIRE_LUA = """
local role_set_key = KEYS[1]
local lease_prefix = ARGV[1]
local meta_prefix = ARGV[2]
local lease_token = ARGV[3]
local holder_id = ARGV[4]
local ttl_ms = tonumber(ARGV[5])
local acquired_at = ARGV[6]

local candidates = redis.call('SMEMBERS', role_set_key)
table.sort(candidates)
for _, username in ipairs(candidates) do
    local lock_key = lease_prefix .. username
    if redis.call('EXISTS', lock_key) == 0 then
        local payload = cjson.encode({
            lease_token = lease_token,
            holder_id = holder_id,
            username = username,
            acquired_at = acquired_at,
            ttl_ms = ttl_ms
        })
        redis.call('SET', lock_key, payload, 'PX', ttl_ms, 'NX')
        local account_json = redis.call('GET', meta_prefix .. username)
        return {username, account_json or '{}'}
    end
end
return nil
"""

RENEW_LUA = """
local lock_key = KEYS[1]
local expected_token = ARGV[1]
local ttl_ms = tonumber(ARGV[2])

local raw = redis.call('GET', lock_key)
if not raw then
    return 0
end
local data = cjson.decode(raw)
if data['lease_token'] ~= expected_token then
    return 0
end
return redis.call('PEXPIRE', lock_key, ttl_ms)
"""

RELEASE_LUA = """
local lock_key = KEYS[1]
local expected_token = ARGV[1]

local raw = redis.call('GET', lock_key)
if not raw then
    return 0
end
local data = cjson.decode(raw)
if data['lease_token'] ~= expected_token then
    return 0
end
return redis.call('DEL', lock_key)
"""
