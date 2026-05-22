from statements.models import BankStatement, BankTransaction, SettlementMatch, SettlementDifference
import io
import csv
from decimal import Decimal
import uuid
import requests
from django.conf import settings

class TransactionServiceClient:
  @staticmethod
  def get_transaction(transaction_id, transaction_date=None):
    try:
      url = f'{settings.TRANSACTION_SERVICE_URL}/transactions/transaction/internal-lookup/'
      params = {'id': str(transaction_id), 'date': str(transaction_date) if transaction_date else ''}
      headers = {'X-Internal-Token': settings.INTERNAL_SERVICE_SECRET, 'Content-Type': 'application/json'}
      response = requests.get(url, params=params, headers=headers, timeout=5)
      if response.status_code == 200:
        return response.json()
      return None
    except requests.RequestException:
      return None

class StatementParserService:
  @staticmethod
  def parse_csv(file, statement):
    decoded_file = file.read().decode('utf-8')
    io_string = io.StringIO(decoded_file)
    reader = csv.DictReader(io_string)
        
    transactions = []
    for row in reader:
      transaction = BankTransaction.objects.create(statement=statement, transaction_date=row['date'], amount=Decimal(row['amount']),  description=row['description'],
        reference_number=row.get('reference', ''), transaction_type=row['type'].lower())
      transactions.append(transaction)
    return transactions

class MatchingEngine:
  @staticmethod
  def auto_match(statement_id):
    statement = BankStatement.objects.get(id=statement_id)
    bank_transactions = BankTransaction.objects.filter(statement=statement)
        
    matched_count = 0
    for bank_txn in bank_transactions:
      internal_txn = None
      valid_uuid = None
      if bank_txn.reference_number:
        try:
          valid_uuid = uuid.UUID(str(bank_txn.reference_number))
          internal_txn = TransactionServiceClient.get_transaction(transaction_id=valid_uuid, transaction_date=bank_txn.transaction_date)
        except (ValueError, TypeError):
          valid_uuid = None
      confidence = MatchingEngine.calculate_confidence(bank_txn, internal_txn)
            
      if confidence >= 80 and valid_uuid:
        internal_amount = Decimal(str(internal_txn.get('amount', '0.00')))
        if internal_amount == bank_txn.amount:
          status_to_set = 'matched'
          matched_count += 1
        else:
          status_to_set = 'disputed'
        SettlementMatch.objects.create(internal_transaction_id=valid_uuid, bank_transaction=bank_txn,
          match_confidence=confidence, status=status_to_set)
      else:
        SettlementMatch.objects.create(internal_transaction_id=valid_uuid, bank_transaction=bank_txn,
          match_confidence=confidence, status = 'unmatched')
    return matched_count
    
  @staticmethod
  def calculate_confidence(bank_txn, internal_txn):
    if not internal_txn:
      return 0
    confidence = 0
    if bank_txn.reference_number and str(bank_txn.reference_number) == str(internal_txn.get('id')):
      confidence += 40
    internal_amount = Decimal(str(internal_txn.get('amount', '0.00')))
    if bank_txn.amount == internal_amount:
      confidence += 40
    if internal_txn.get('status') in ['completed', 'settled']:
      confidence += 20
        
    return confidence
    
  @staticmethod
  def flag_differences(statement_id):
    statement = BankStatement.objects.get(id=statement_id)
    unmatched = SettlementMatch.objects.filter(bank_transaction__statement=statement, status__in=['unmatched', 'disputed'])
    difference_count = 0
    for match in unmatched:
      if match.status == 'unmatched':
        SettlementDifference.objects.create(internal_transaction_id=match.internal_transaction_id, bank_transaction=match.bank_transaction,
         difference_amount=match.bank_transaction.amount, reason = 'no matching inter trans is pres.')
        difference_count += 1
      elif match.status == 'disputed':
        internal_txn = TransactionServiceClient.get_transaction(transaction_id=match.internal_transaction_id, transaction_date=match.bank_transaction.transaction_date)
        if internal_txn:
          internal_amt = Decimal(str(internal_txn.get('amount', '0.00')))
          diff_variance = abs(internal_amt - match.bank_transaction.amount)
            
          SettlementDifference.objects.create(internal_transaction_id=match.internal_transaction_id, bank_transaction=match.bank_transaction, difference_amount=diff_variance, 
            reason = f'amount variance {internal_amt}, bank: {match.bank_transaction.amount}')
          difference_count += 1
    return difference_count

class SettlementService:
  @staticmethod
  def settlement_statement(statement_id):
    statement = BankStatement.objects.get(id=statement_id)
    statement.status = 'processing'
    statement.save()
    matched_count = MatchingEngine.auto_match(statement_id)
    difference_count = MatchingEngine.flag_differences(statement_id)
    statement.status = 'completed'
    statement.save()
    return {'matched_count': matched_count, 'difference_count': difference_count}
    
  @staticmethod
  def resolve_difference(difference_id, resolution):
    difference = SettlementDifference.objects.get(id=difference_id)
    difference.is_resolved = True
    difference.resolution_notes = resolution
    difference.save()
    return difference