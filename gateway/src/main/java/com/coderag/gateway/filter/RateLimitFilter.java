package com.coderag.gateway.filter;

import java.nio.charset.StandardCharsets;
import java.time.Instant;
import java.util.Map;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.core.Ordered;
import org.springframework.core.annotation.Order;
import org.springframework.core.io.buffer.DataBuffer;
import org.springframework.http.HttpMethod;
import org.springframework.http.HttpStatus;
import org.springframework.http.MediaType;
import org.springframework.stereotype.Component;
import org.springframework.web.server.ServerWebExchange;
import org.springframework.web.server.WebFilter;
import org.springframework.web.server.WebFilterChain;

import reactor.core.publisher.Mono;
import software.amazon.awssdk.services.dynamodb.DynamoDbClient;
import software.amazon.awssdk.services.dynamodb.model.AttributeValue;
import software.amazon.awssdk.services.dynamodb.model.ReturnValue;
import software.amazon.awssdk.services.dynamodb.model.UpdateItemRequest;
import software.amazon.awssdk.services.dynamodb.model.UpdateItemResponse;

/**
 * IP-based sliding-window rate limiter backed by DynamoDB.
 *
 * Applies route-specific per-minute limits keyed on client IP (from X-Forwarded-For
 * when behind Vercel/proxies, falling back to remoteAddress) so users cannot bypass
 * limits by rotating client-side user IDs:
 *   - POST /ingest: strict cap to protect EC2 CPU/RAM and GitHub API quota
 *   - POST /chat: moderate cap to protect Gemini API spend
 *   - POST /auth/*: moderate cap on token generation
 *   - GET /ingest/status/* & other routes: generous cap for status polling
 */
@Component
@Order(Ordered.HIGHEST_PRECEDENCE + 1) // Run after JWT filter
public class RateLimitFilter implements WebFilter {

    private static final Logger log = LoggerFactory.getLogger(RateLimitFilter.class);
    private static final long WINDOW_SIZE_SECONDS = 60;

    private final DynamoDbClient dynamoDb;
    private final String tableName;
    private final int defaultMaxRequests;
    private final int ingestMaxRequests;
    private final int chatMaxRequests;
    private final int authMaxRequests;

    public RateLimitFilter(
            DynamoDbClient dynamoDb,
            @Value("${aws.dynamodb.rate-limits-table}") String tableName,
            @Value("${rate-limit.requests-per-minute:60}") int defaultMaxRequests,
            @Value("${rate-limit.ingest-requests-per-minute:5}") int ingestMaxRequests,
            @Value("${rate-limit.chat-requests-per-minute:20}") int chatMaxRequests,
            @Value("${rate-limit.auth-requests-per-minute:20}") int authMaxRequests
    ) {
        this.dynamoDb = dynamoDb;
        this.tableName = tableName;
        this.defaultMaxRequests = defaultMaxRequests;
        this.ingestMaxRequests = ingestMaxRequests;
        this.chatMaxRequests = chatMaxRequests;
        this.authMaxRequests = authMaxRequests;
    }

    @Override
    public Mono<Void> filter(ServerWebExchange exchange, WebFilterChain chain) {
        String path = exchange.getRequest().getPath().value();
        HttpMethod method = exchange.getRequest().getMethod();

        // Skip rate limiting for health checks and CORS preflight
        if (HttpMethod.OPTIONS.equals(method) || path.startsWith("/health") || path.startsWith("/actuator")) {
            return chain.filter(exchange);
        }

        String bucket;
        int limit;
        if (HttpMethod.POST.equals(method) && path.equals("/ingest")) {
            bucket = "ingest";
            limit = ingestMaxRequests;
        } else if (HttpMethod.POST.equals(method) && path.equals("/chat")) {
            bucket = "chat";
            limit = chatMaxRequests;
        } else if (path.startsWith("/auth/")) {
            bucket = "auth";
            limit = authMaxRequests;
        } else {
            bucket = "general";
            limit = defaultMaxRequests;
        }

        String clientIp = resolveClientIp(exchange);
        long windowId = Instant.now().getEpochSecond() / WINDOW_SIZE_SECONDS;
        String key = "ratelimit#" + bucket + "#" + clientIp + "#" + windowId;

        return Mono.fromCallable(() -> checkAndIncrement(key, limit))
                .flatMap(allowed -> {
                    if (!allowed) {
                        log.warn("Rate limit exceeded for bucket={} ip={}", bucket, clientIp);
                        exchange.getResponse().setStatusCode(HttpStatus.TOO_MANY_REQUESTS);
                        exchange.getResponse().getHeaders().add("X-RateLimit-Limit", String.valueOf(limit));
                        exchange.getResponse().getHeaders().add("Retry-After", "60");
                        exchange.getResponse().getHeaders().setContentType(MediaType.APPLICATION_JSON);
                        byte[] bytes = "{\"error\":\"Rate limit exceeded. Please wait a minute before trying again.\"}"
                                .getBytes(StandardCharsets.UTF_8);
                        DataBuffer buffer = exchange.getResponse().bufferFactory().wrap(bytes);
                        return exchange.getResponse().writeWith(Mono.just(buffer));
                    }

                    exchange.getResponse().getHeaders().add("X-RateLimit-Limit", String.valueOf(limit));
                    return chain.filter(exchange);
                });
    }

    private String resolveClientIp(ServerWebExchange exchange) {
        String forwardedFor = exchange.getRequest().getHeaders().getFirst("X-Forwarded-For");
        if (forwardedFor != null && !forwardedFor.isBlank()) {
            return forwardedFor.split(",")[0].trim();
        }
        var remoteAddress = exchange.getRequest().getRemoteAddress();
        return remoteAddress != null ? remoteAddress.getAddress().getHostAddress() : "unknown";
    }

    /**
     * Atomically increment the request counter for the current 60s window and
     * enforce the bucket limit. Fails open if DynamoDB is unreachable.
     */
    private boolean checkAndIncrement(String key, int limit) {
        try {
            long ttl = Instant.now().getEpochSecond() + (WINDOW_SIZE_SECONDS * 2);

            UpdateItemResponse response = dynamoDb.updateItem(UpdateItemRequest.builder()
                    .tableName(tableName)
                    .key(Map.of("key", AttributeValue.builder().s(key).build()))
                    .updateExpression("ADD #c :inc SET #ttl = :ttl")
                    .expressionAttributeNames(Map.of(
                            "#c", "count",
                            "#ttl", "ttl"
                    ))
                    .expressionAttributeValues(Map.of(
                            ":inc", AttributeValue.builder().n("1").build(),
                            ":ttl", AttributeValue.builder().n(String.valueOf(ttl)).build()
                    ))
                    .returnValues(ReturnValue.UPDATED_NEW)
                    .build());

            int newCount = Integer.parseInt(response.attributes().get("count").n());
            return newCount <= limit;
        } catch (Exception e) {
            log.error("Rate limit check failed, allowing request: {}", e.getMessage());
            return true;
        }
    }
}
