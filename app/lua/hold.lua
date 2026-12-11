-- Take one free seat and hold it. Runs atomically: no other request can run between lines.
--
-- KEYS[1] cfg hash        KEYS[2] free-seat list   KEYS[3] holds sorted set
-- KEYS[4] idempotency key
-- KEYS[5] central queue: the access-token key | edge queue: the "place used" key
-- KEYS[6] q:admitted (edge queue: everyone at or below this place may book)
-- ARGV[1] new hold id     ARGV[2] user id          ARGV[3] now (ms)
-- ARGV[4] hold-hash key prefix ("ev:<id>:hold:")
-- ARGV[5] edge queue: the place in line from a token whose signature the app already
--         checked ('' if there was no valid token)
--
-- Returns one of:
--   {'ok', hold_id, seat, expires}
--   {'duplicate', hold_id, seat, expires, status}   same Idempotency-Key seen before
--   {'no_event'} | {'not_admitted'} | {'all_held'} | {'sold_out'}

if redis.call('EXISTS', KEYS[1]) == 0 then return {'no_event'} end

-- 1. Double-click / retry: same user + same Idempotency-Key -> return the first result.
local prev = redis.call('GET', KEYS[4])
if prev then
  local h = redis.call('HMGET', ARGV[4] .. prev, 'seat', 'expires', 'status')
  return {'duplicate', prev, h[1] or '', h[2] or '', h[3] or ''}
end

local cfg = redis.call('HMGET', KEYS[1], 'hold_ms', 'queue_enabled')
local hold_ms = tonumber(cfg[1])

-- 2. Waiting room: only people let in by the queue may book, once.
if cfg[2] == '1' then
  -- Central queue: the token was handed out by the server and stored here.
  if redis.call('GET', KEYS[5]) ~= ARGV[2] then return {'not_admitted'} end
elseif cfg[2] == '2' then
  -- Edge queue: the token carries its own place in line (signed, so it can't be forged).
  -- The server only checks that place has been let in and hasn't booked before.
  if ARGV[5] == '' then return {'not_admitted'} end
  if tonumber(ARGV[5]) > tonumber(redis.call('GET', KEYS[6]) or '0') then
    return {'not_admitted'}
  end
  if redis.call('EXISTS', KEYS[5]) == 1 then return {'not_admitted'} end
end

-- 3. Take a seat. LPOP gives each seat number to exactly one caller.
local seat = redis.call('LPOP', KEYS[2])
if not seat then
  if redis.call('ZCARD', KEYS[3]) > 0 then return {'all_held'} end  -- may free up later
  return {'sold_out'}
end

-- 4. Record the hold: expiry in the sorted set, details in a hash.
local expires = tonumber(ARGV[3]) + hold_ms
local hkey = ARGV[4] .. ARGV[1]
redis.call('ZADD', KEYS[3], expires, ARGV[1])
redis.call('HSET', hkey, 'seat', seat, 'user', ARGV[2], 'expires', expires, 'status', 'held')
redis.call('PEXPIRE', hkey, hold_ms + 86400000)        -- keep the record a day for lookups
redis.call('SET', KEYS[4], ARGV[1], 'PX', hold_ms + 86400000)
-- Use up the queue token. Overwrite it, don't delete it: a deleted key could be re-created
-- by the next status poll, letting one admission book seat after seat.
if cfg[2] == '1' then redis.call('SET', KEYS[5], 'used', 'KEEPTTL') end
if cfg[2] == '2' then redis.call('SET', KEYS[5], '1', 'EX', 86400) end

return {'ok', ARGV[1], seat, tostring(expires)}
