#!/bin/bash
echo --------------------------------------------------------------------------------
echo Stopping Redis
echo --------------------------------------------------------------------------------
echo

REDIS_FORMULA=redis
if [ -x "$(brew --prefix)/opt/cedar-redis/bin/redis-server" ]; then
  REDIS_FORMULA=cedar-redis
fi
brew services stop "$REDIS_FORMULA"
