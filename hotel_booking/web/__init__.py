"""表现层 Web REST API 与静态前端服务包。"""

from hotel_booking.web.server import HotelHTTPServer, RestApiRouter, create_server

__all__ = ["HotelHTTPServer", "RestApiRouter", "create_server"]
