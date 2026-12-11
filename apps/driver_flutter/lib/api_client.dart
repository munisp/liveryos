import 'package:dio/dio.dart';

/// Shared bench REST client for the driver app.
///
/// Every request carries the Keycloak bearer token, the tenant header and
/// a correlation id (echoed back by the bench as X-Correlation-Id so a
/// driver complaint can be traced end-to-end). Errors are surfaced to the
/// caller — this client NEVER swallows a failure into fake success.
class ApiClient {
  final Dio dio;
  final String tenant;
  String? _bearer;

  ApiClient({required String baseUrl, required this.tenant})
      : dio = Dio(BaseOptions(
          baseUrl: baseUrl,
          connectTimeout: const Duration(seconds: 8),
          receiveTimeout: const Duration(seconds: 15),
        )) {
    dio.interceptors.add(InterceptorsWrapper(onRequest: (options, handler) {
      final token = _bearer;
      if (token != null) options.headers['Authorization'] = 'Bearer $token';
      options.headers['X-Tenant'] = tenant;
      options.headers['X-Correlation-Id'] = _newCorrelationId();
      handler.next(options);
    }));
  }

  void setToken(String? token) => _bearer = token;

  static String _newCorrelationId() {
    final now = DateTime.now().toUtc().microsecondsSinceEpoch;
    return 'drv-${now.toRadixString(16)}';
  }
}
