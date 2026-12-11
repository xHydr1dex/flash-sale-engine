-- Let the next batch of the waiting room in. Called by every worker's background loop,
-- often. The last_tick check makes sure only ONE batch goes in per interval, however
-- many workers call it.
--
-- Everyone with position <= q:admitted may book. Positions are handed out in join
-- order (join.lua), so admitting "the next 100" is just: admitted += 100.
-- (Rate: batch_size people per batch_interval_ms. Pick it below what the server can
-- serve; each person let in makes about 2 requests, hold and confirm.)
--
-- KEYS[1] cfg  KEYS[2] q:seq  KEYS[3] q:admitted  KEYS[4] q:last_tick
-- KEYS[5] free-seat list      KEYS[6] holds sorted set
-- ARGV[1] now (ms)
-- Returns the new admitted position, or -1 if it wasn't time yet.

local cfg = redis.call('HMGET', KEYS[1], 'queue_enabled', 'batch_size', 'batch_interval_ms')
if cfg[1] ~= '1' and cfg[1] ~= '2' then return -1 end  -- 1 = central queue, 2 = edge

local now = tonumber(ARGV[1])
local last = tonumber(redis.call('GET', KEYS[4]) or '0')
if now - last < tonumber(cfg[3]) then return -1 end
redis.call('SET', KEYS[4], now)

local seq = tonumber(redis.call('GET', KEYS[2]) or '0')
local admitted = tonumber(redis.call('GET', KEYS[3]) or '0')
if admitted >= seq then return admitted end                -- nobody waiting

-- Never let in more people than there are free seats right now. If every seat is sold or
-- held, nobody moves: they wait on the queue page (which says "sold out" once nothing is
-- held either) instead of being let in only to be told "all seats are held".
-- When holds expire, their seats come back and the line moves again.
local free = redis.call('LLEN', KEYS[5])
if free == 0 then return admitted end

admitted = math.min(seq, admitted + math.min(tonumber(cfg[2]), free))
redis.call('SET', KEYS[3], admitted)
return admitted
