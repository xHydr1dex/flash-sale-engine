-- Join the waiting room. Joining twice keeps your original place (refreshing the page
-- must not send you to the back of the line).
--
-- KEYS[1] cfg hash   KEYS[2] queue sequence counter   KEYS[3] this user's position key
-- Returns {'ok', position} | {'no_event'} | {'queue_off'}

if redis.call('EXISTS', KEYS[1]) == 0 then return {'no_event'} end
if redis.call('HGET', KEYS[1], 'queue_enabled') ~= '1' then return {'queue_off'} end
local pos = redis.call('GET', KEYS[3])
if not pos then
  pos = redis.call('INCR', KEYS[2])
  redis.call('SET', KEYS[3], pos, 'EX', 86400)
end
return {'ok', tonumber(pos)}
