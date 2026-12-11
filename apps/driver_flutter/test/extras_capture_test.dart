import 'package:flutter_test/flutter_test.dart';
import 'package:liveryos_driver/api_client.dart';
import 'package:liveryos_driver/extras_capture.dart';

void main() {
  test('waiting is computed, never typed', () {
    final d = ExtraDraft.waiting(25, 120); // 25 min × 1.20
    expect(d.computedWaitingMinor, 3000);
    expect(d.amountMinor, isNull); // driver never enters a waiting amount
  });

  test('receipt gate mirrors server threshold', () {
    final extras = ExtrasCapture(
      _client(),
      rideId: 'R-1',
      rideCurrency: 'EUR',
    );
    // 60.00 EUR > 50.00 threshold without receipt -> refused locally
    final err = extras.validate(ExtraDraft.cash(kExtraTolls, 6000, false));
    expect(err, contains('Receipt required'));
    // with receipt -> ok
    expect(extras.validate(ExtraDraft.cash(kExtraTolls, 6000, true)), isNull);
  });

  test('non-repeatable kinds refuse duplicates; tolls repeat', () {
    final extras = ExtrasCapture(_client(),
        rideId: 'R-1', rideCurrency: 'EUR');
    extras.captured.add(ExtraDraft.cash(kExtraParking, 500, true));
    expect(extras.validate(ExtraDraft.cash(kExtraParking, 500, true)),
        contains('already captured'));
    expect(extras.validate(ExtraDraft.cash(kExtraTolls, 500, true)), isNull);
  });

  test('offline queue labels pending, never claims captured', () {
    final extras = ExtrasCapture(_client(),
        rideId: 'R-1', rideCurrency: 'EUR');
    extras.queued.add(ExtraDraft.cash(kExtraTolls, 500, true));
    expect(extras.statusLabel, contains('queued offline'));
    expect(extras.statusLabel, isNot(contains('synced')));
  });
}

ApiClient _client() =>
    ApiClient(baseUrl: 'http://localhost', tenant: 'lisboa_prime');
// ApiClient's constructor performs no I/O; validation tests never touch
// the network.
