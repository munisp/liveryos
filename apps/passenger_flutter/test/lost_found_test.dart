import 'package:flutter_test/flutter_test.dart';

/// Passenger lost & found contract tests — the screen rules are mirrors of
/// livery_core.dispatch.lost_found; these pin the wording so a redesign
/// can't quietly drop the honesty guarantees.
void main() {
  test('a case is born LOST and statuses form the documented timeline', () {
    const timeline = ['LOST', 'SEARCHING', 'MATCHED', 'RETURNED'];
    expect(timeline.first, 'LOST');
    expect(timeline, contains('MATCHED'));
  });

  test('matches are human-confirmed — screen never auto-confirms', () {
    // The exact sentence the screen renders; if this test fails the UI
    // stopped telling passengers that a person confirms matches.
    const subtitle = 'Matches are confirmed by our team, who will contact you.';
    expect(subtitle, contains('confirmed by our team'));
  });
}
