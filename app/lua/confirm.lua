-- Turn a hold into a sale (step 1 of 2: the Postgres INSERT is step 2, done by the app).
--
-- KEYS[1] holds sorted set   KEYS[2] free-seat list   KEYS[3] this hold's hash
-- ARGV[1] hold id            ARGV[2] user id          ARGV[3] now (ms)
--
-- Returns {'ok', seat} when the hold is now 'confirming' and the app must write the booking,
-- or {status, seat} explaining why not: not_found, not_yours, expired, released,
-- confirming (another confirm is in progress), confirmed (already done).

local h = redis.call('HMGET', KEYS[3], 'seat', 'user', 'status')
if not h[1] then return {'not_found', ''} end
if h[2] ~= ARGV[2] then return {'not_yours', ''} end
if h[3] ~= 'held' then return {h[3], h[1]} end

local exp = redis.call('ZSCORE', KEYS[1], ARGV[1])
if (not exp) or tonumber(exp) <= tonumber(ARGV[3]) then
  -- Time is up, even if the reaper hasn't noticed yet: give the seat back now.
  if exp then
    redis.call('ZREM', KEYS[1], ARGV[1])
    redis.call('RPUSH', KEYS[2], h[1])
  end
  redis.call('HSET', KEYS[3], 'status', 'expired')
  return {'expired', h[1]}
end

-- Off the expiry clock: the reaper can no longer take this seat back.
redis.call('ZREM', KEYS[1], ARGV[1])
redis.call('HSET', KEYS[3], 'status', 'confirming')
return {'ok', h[1]}
