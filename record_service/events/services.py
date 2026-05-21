from django.db import transaction
from events.models import EventProjection, RecordEvent
from record_center.router import RecordRouter
from operator import attrgetter
from django.conf import settings
from events.utils import get_db_shard

def deep_merge(dict1, dict2):
  for key, value in dict2.items():
    if isinstance(value, dict) and isinstance(dict1.get(key), dict):
      deep_merge(dict1[key], value)
    else:
      dict1[key] = value
  return dict1

class ProjectionBuilder:
  @classmethod
  def update_projection(cls, event):
    db_name = get_db_shard(event.aggregate_id)
    with transaction.atomic(using=db_name):
      projection, created = EventProjection.objects.using(db_name).select_for_update().get_or_create(aggregate_id=event.aggregate_id,
        defaults={'aggregate_type': event.aggregate_type, 'last_event_id': event.id, 'version': 0, 'trace_id': event.trace_id})
      updated_state = projection.current_state.copy()
      
      deep_merge(updated_state, event.payload)
      projection.current_state = updated_state
      projection.last_event_id = event.id
      projection.version += 1
      projection.trace_id = event.trace_id
        
      projection.save(using=db_name)
      return projection

  @classmethod
  def rebuild_projection(cls, aggregate_id):
    db_name = get_db_shard(aggregate_id)
    events = EventStore.get_events_for_aggregate(aggregate_id)
    if not events:
      return None
    rebuilt_state = {}
    last_event = None 
    for event in events:
      deep_merge(rebuilt_state, event.payload)
      last_event = event

    projection, _ = EventProjection.objects.using(db_name).update_or_create(aggregate_id=aggregate_id,
      defaults={'aggregate_type': last_event.aggregate_type, 'current_state': rebuilt_state, 'last_event_id': last_event.id, 
        'version': events.count(), 'trace_id': last_event.trace_id})
    return projection

class EventStore:
  @classmethod
  def append_event(cls, event_type, aggregate_id, aggregate_type, payload, user_id=None, trace_id=None):
    db_name = get_db_shard(aggregate_id)
    with transaction.atomic(using=db_name):
      event = RecordEvent.objects.using(db_name).create(event_type=event_type, aggregate_id=aggregate_id,
        aggregate_type=aggregate_type, payload=payload, user_id=user_id, trace_id=trace_id)       
      ProjectionBuilder.update_projection(event)
      return event

  @classmethod
  def get_events_for_aggregate(cls, aggregate_id):
    db_name = get_db_shard(aggregate_id)
    return RecordEvent.objects.using(db_name).filter(aggregate_id=aggregate_id).order_by('created_at')

  @classmethod
  def replay_events(cls, aggregate_id):
    events = cls.get_events_for_aggregate(aggregate_id)
    state = {}
    for event in events:
      deep_merge(state, event.payload)
    return state

  @classmethod
  def get_event_stream(cls, start_id=None):
    shards = list(settings.DATABASES.keys())
    combined_stream = []
    for db in shards:
      queryset = RecordEvent.objects.using(db).all()
      if start_id:
        queryset = queryset.filter(id__gt=start_id)
      combined_stream.extend(list(queryset))
    return sorted(combined_stream, key=attrgetter('created_at'))