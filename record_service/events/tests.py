from django.test import TransactionTestCase
import uuid
from events.services import EventStore, ProjectionBuilder
from django.core.exceptions import ValidationError
from events.models import RecordEvent, EventProjection
import threading
from django.db import connections
from unittest.mock import patch
from rest_framework.test import APITestCase
from django.urls import reverse

class EventStoreAndShardingTests(TransactionTestCase):
  databases = {'default', 'record_shard_1', 'record_shard_2'}

  def setUp(self):
    self.shard_1_uuid = uuid.UUID('e4b2d1a6-8b3c-4f12-9a7e-5d6c7b8a9e02')
    self.shard_2_uuid = uuid.UUID('f81d4fae-7dec-11d0-a765-00a0c91e6bf3')
    self.agg_type = 'wallet'

  def test_bulk_update_bypasses_immutability(self):
    EventStore.append_event('WALLET_CREATED', self.shard_1_uuid, self.agg_type, {'status': 'active'})
    with self.assertRaises(ValidationError):
      RecordEvent.objects.using('record_shard_1').filter(aggregate_id=self.shard_1_uuid).update(payload={'status': 'hacked'})

  def test_nested_payload_shallow_merge_data_loss(self):
    EventStore.append_event('DEPOSITED', self.shard_1_uuid, self.agg_type, {'balances': {'pkr': 1000}})
    EventStore.append_event('DEPOSITED', self.shard_1_uuid, self.agg_type, {'balances': {'usd': 50}})
    projection = EventProjection.objects.using('record_shard_1').get(aggregate_id=self.shard_1_uuid)
    current_state = projection.current_state
    self.assertIn('pkr', current_state.get('balances', {}))
    self.assertIn('usd', current_state.get('balances', {}))                      

  def test_projection_builder_race_condition(self):
    EventStore.append_event('CREATED', self.shard_1_uuid, self.agg_type, {'count': 0})
    
    def append_concurrent_event():
      try:
        event = RecordEvent.objects.using('record_shard_1').create(event_type = 'INCREMENTED', aggregate_id=self.shard_1_uuid, aggregate_type=self.agg_type, payload={'increment': 1})
        ProjectionBuilder.update_projection(event)
      finally:
        connections.close_all()
    t1 = threading.Thread(target=append_concurrent_event)
    t2 = threading.Thread(target=append_concurrent_event)
    t1.start()
    t2.start()
    t1.join()
    t2.join()
    projection = EventProjection.objects.using('record_shard_1').get(aggregate_id=self.shard_1_uuid)
    self.assertEqual(projection.version, 3)          
    
  @patch('events.services.ProjectionBuilder.update_projection')
  def test_transaction_atomic_wrong_database(self, mock_update):
    mock_update.side_effect = Exception('projection failed!')
    try:
      EventStore.append_event('CREATED', self.shard_1_uuid, self.agg_type, {})
    except Exception:
      pass
    events_in_shard = RecordEvent.objects.using('record_shard_1').filter(aggregate_id=self.shard_1_uuid)
    self.assertEqual(events_in_shard.count(), 0)                

  def test_get_event_stream_misses_shards(self):
    EventStore.append_event('EV_1', self.shard_1_uuid, self.agg_type, {})
    EventStore.append_event('EV_2', self.shard_2_uuid, self.agg_type, {})
    stream = EventStore.get_event_stream()
    self.assertEqual(len(stream), 2)
    
class EventViewSetBusinessLogicTests(APITestCase):
  databases = {'default', 'record_shard_1', 'record_shard_2'}

  def setUp(self):
    self.user_a_id = uuid.UUID('a8b4c3d2-e1f0-4a9b-8c7d-6e5f4a3b2c1d')
    self.user_b_id = uuid.UUID('f7e6d5c4-b3a2-4981-a7b6-c5d4e3f2a1b0')
    self.wallet_a_id = uuid.UUID('1c2b3a4d-5e6f-4789-b0a1-d2c3b4a5e6f7')
    self.wallet_b_id = uuid.UUID('9d8c7b6a-5f4e-4321-a0b1-c2d3e4f5a6b7')
    self.auth_user_a = {'user_id': str(self.user_a_id), 'control': 'user', 'is_kyc_verified': True}
    self.auth_user_b = {'user_id': str(self.user_b_id), 'control': 'user', 'is_kyc_verified': True}
    EventStore.append_event('WALLET_CREATED', self.wallet_b_id, 'wallet', {'balance': 500}, user_id=self.user_b_id)

  def test_append_endpoint_rejects_missing_internal_service_key(self):
    url = reverse('event-append')
    response = self.client.post(url, {'event_type': 'CHECK', 'aggregate_id': str(self.wallet_a_id), 'aggregate_type': 'wallet', 'payload': {}}, format='json')
    self.assertEqual(response.status_code, 403)

  def test_cross_user_wallet_access_returns_forbidden(self):
    url = reverse('event-wallet-events', kwargs={'wallet_id': str(self.wallet_b_id)})
    self.client.force_authenticate(user=None, token=self.auth_user_a)
    response = self.client.get(url)
    self.assertEqual(response.status_code, 403)

  def test_wallet_events_endpoint_handles_malformed_auth_gracefully(self):
    url = reverse('event-wallet-events', kwargs={'wallet_id': str(self.wallet_a_id)})
    self.client.force_authenticate(user=None, token=None)
    response = self.client.get(url)
    self.assertIn(response.status_code, [401, 403])