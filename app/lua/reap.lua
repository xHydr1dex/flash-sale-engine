-- Return seats from expired holds to the free list. Run every fraction of a second by
-- each worker's background loop. Safe to run from many workers at once: each expired
-- hold is removed (ZREM) and its seat returned inside the same atomic script, so a
-- second runner finds nothing left to do.
--
-- KEYS[1] holds sorted set   KEYS[2] free-seat list
-- ARGV[1] now (ms)           ARGV[2] max holds per run   ARGV[3] hold-hash key prefix
-- Returns how many holds expired.

local ids = redis.call('ZRANGEBYSCORE', KEYS[1], '-inf', ARGV[1], 'LIMIT', 0, ARGV[2])
for _, id in ipairs(ids) do
  local hkey = ARGV[3] .. id
  local seat = redis.call('HGET', hkey, 'seat')
  redis.call('ZREM', KEYS[1], id)
  if seat then
    redis.call('RPUSH', KEYS[2], seat)
    redis.call('HSET', hkey, 'status', 'expired')
  end
end
return #ids
