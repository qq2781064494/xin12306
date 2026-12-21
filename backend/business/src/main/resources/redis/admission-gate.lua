local challenge = redis.call('GET', KEYS[1])
if not challenge then return 0 end

local binding = ARGV[2]
if challenge == binding then return 2 end
if challenge == 'permit:' .. binding then return 5 end
if challenge == 'sent:' .. binding then return 7 end
if challenge == 'soldout:' .. binding then return 4 end
if string.lower(challenge) ~= string.lower(ARGV[1]) then return 0 end
local ttl = redis.call('PTTL', KEYS[1])
if ttl <= 0 then return 0 end

if KEYS[2] then
    -- Preserve request identity independently of the captcha, which can be refreshed by the client.
    local previous = redis.call('GET', KEYS[5])
    if previous then
        if previous == binding then return 5 end
        return 0
    end
    local remaining = redis.call('GET', KEYS[2])
    if remaining then
        if tonumber(remaining) <= 0 then return 3 end
        local poolTtl = redis.call('PTTL', KEYS[2])
        if poolTtl <= 0 then return 8 end
        local clock = redis.call('TIME')
        local now = tonumber(clock[1]) * 1000 + math.floor(tonumber(clock[2]) / 1000)
        local expires = now + tonumber(ARGV[5])
        redis.call('DECR', KEYS[2])
        redis.call('HSET', KEYS[3], ARGV[3], KEYS[2] .. '|' .. ARGV[4] .. '|' .. string.format('%.0f', expires))
        redis.call('ZADD', KEYS[4], now, ARGV[3])
        -- Retain the binding through the entire lifetime of the provisioned pool.
        redis.call('PSETEX', KEYS[5], math.max(ttl, poolTtl), binding)
        redis.call('PSETEX', KEYS[1], ttl, 'permit:' .. binding)
        return 6
    end
end

redis.call('PSETEX', KEYS[1], ttl, binding)
return 1
