-- After the Postgres write: record how the confirm ended.
--
-- KEYS[1] this hold's hash   KEYS[2] free-seat list
-- ARGV[1] outcome: 'confirmed' | 'failed_return' (DB error: seat goes back on sale)
--                  | 'failed_keep' (seat already sold in Postgres: never resell it)

local seat = redis.call('HGET', KEYS[1], 'seat')
if redis.call('HGET', KEYS[1], 'status') ~= 'confirming' then return 0 end
if ARGV[1] == 'confirmed' then
  redis.call('HSET', KEYS[1], 'status', 'confirmed')
elseif ARGV[1] == 'failed_return' then
  redis.call('RPUSH', KEYS[2], seat)
  redis.call('HSET', KEYS[1], 'status', 'failed')
else
  redis.call('HSET', KEYS[1], 'status', 'failed')
end
return 1
