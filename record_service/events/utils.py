import uuid

def get_db_shard(aggregate_id):
  if not aggregate_id:
    return 'default'
  try:
    shard_index = (uuid.UUID(str(aggregate_id)).int % 2) + 1
    return f'record_shard_{shard_index}'
  except (ValueError, TypeError):
    return 'default'