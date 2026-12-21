local lease = redis.call('HGET', KEYS[1], ARGV[1])
if not lease then
    redis.call('ZREM', KEYS[2], ARGV[1])
    return 0
end
if ARGV[2] == 'poll' then
    -- Another scheduler may have completed this lease while the database was being read.
    redis.call('ZADD', KEYS[2], 'XX', ARGV[3], ARGV[1])
    return 0
end
local pool = string.match(lease, '^([^|]+)|')
if ARGV[2] == 'release' and redis.call('EXISTS', pool) == 1 then
    redis.call('INCR', pool)
end
redis.call('HDEL', KEYS[1], ARGV[1])
redis.call('ZREM', KEYS[2], ARGV[1])
return 1
