-- Give a held seat back before its time is up ("cancel" button, or user closed checkout).
--
-- KEYS[1] holds sorted set   KEYS[2] free-seat list   KEYS[3] this hold's hash
-- ARGV[1] hold id            ARGV[2] user id
-- Returns 'released' (also when it already was: releasing twice is not an error),
-- or the hold's current status if it can't be released (confirmed, expired...).

local h = redis.call('HMGET', KEYS[3], 'seat', 'user', 'status')
if not h[1] then return 'not_found' end
if h[2] ~= ARGV[2] then return 'not_found' end            -- don't reveal others' holds
if h[3] ~= 'held' then return h[3] end

-- ZREM returns 1 only if the hold was still on the clock. If the reaper got there first,
-- it already returned the seat, and pushing it again would create a duplicate seat.
if redis.call('ZREM', KEYS[1], ARGV[1]) == 1 then
  redis.call('RPUSH', KEYS[2], h[1])
end
redis.call('HSET', KEYS[3], 'status', 'released')
return 'released'
