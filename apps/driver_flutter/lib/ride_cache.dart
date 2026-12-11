import 'dart:convert';

import 'package:shared_preferences/shared_preferences.dart';
import 'package:url_launcher/url_launcher.dart';

import 'ride_queue.dart';

/// Offline ride-detail cache + navigation deep-links.
///
/// Cache rule: every fetch overwrites the cache with a UTC timestamp; on
/// offline reads the UI must show "last known — <timestamp>", never
/// presenting cached detail as current.
class RideCache {
  static const _prefix = 'livery.driver.ridecache.';

  static Future<void> save(String tenant, Ride ride) async {
    final prefs = await SharedPreferences.getInstance();
    await prefs.setString('$_prefix$tenant.${ride.id}', jsonEncode({
      'cached_at': DateTime.now().toUtc().toIso8601String(),
      'ride': {
        'ride_id': ride.id,
        'passenger': ride.passengerName,
        'pickup_address': ride.pickupAddress,
        'pickup_at': ride.pickupAt.toIso8601String(),
        'status': ride.status.name,
      },
    }));
  }

  /// Returns (ride json, cachedAt) or (null, null). Caller MUST label.
  static Future<(Map<String, dynamic>?, String?)> read(
      String tenant, String rideId) async {
    final prefs = await SharedPreferences.getInstance();
    final raw = prefs.getString('$_prefix$tenant.$rideId');
    if (raw == null) return (null, null);
    final j = jsonDecode(raw) as Map<String, dynamic>;
    return (j['ride'] as Map<String, dynamic>, j['cached_at'] as String);
  }
}

/// Open turn-by-turn navigation to the pickup/dropoff in the driver's
/// maps app of choice. We never re-implement navigation in-app — the geo:
/// intent hands off to Google Maps / Waze / OsmAnd, whichever is installed.
Future<bool> openNavigation(double lat, double lng, {String? label}) async {
  final geo = Uri.parse('geo:$lat,$lng?q=$lat,$lng'
      '${label != null ? '(${Uri.encodeComponent(label)})' : ''}');
  if (await canLaunchUrl(geo)) return launchUrl(geo);
  // Fallback for devices without a geo: handler (rare on Android, iOS):
  final web = Uri.parse(
      'https://www.google.com/maps/dir/?api=1&destination=$lat,$lng');
  return launchUrl(web, mode: LaunchMode.externalApplication);
}
