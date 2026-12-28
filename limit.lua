-- KEYS[1] is a sorted set for a single client and policy.
-- ARGV contains the quota, window length in ms and a unique attempt ID.
local key = KEYS[1]
local quota, window = tonumber(ARGV[1]), tonumber(ARGV[2])
local t = redis.call("TIME")
local now = tonumber(t[1]) * 1000 + math.floor(tonumber(t[2]) / 1000)

-- Only events in (now - window, now] count. Rejections never extend the wait.
redis.call("ZREMRANGEBYSCORE", key, "-inf", now - window)
local used = redis.call("ZCARD", key)
if used >= quota then
    local oldest = redis.call("ZRANGE", key, 0, 0, "WITHSCORES")
    return {0, 0, tonumber(oldest[2]) + window - now}
end

-- Equal timestamps are common under load. The member must be unique.
redis.call("ZADD", key, now, ARGV[3])
redis.call("PEXPIRE", key, window)
return {1, quota - used - 1, 0}
