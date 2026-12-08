use axum::body::Body;
use axum::extract::Request;
use axum::http::{Method, StatusCode};
use axum::{Json, Router};
use bytes::Bytes;
use futures_util::{StreamExt, stream};
use gateway_bin::{
    DataplaneMode, DataplanePlatforms, GatewayHttpState, GatewayRole, HandoverCoordinator,
    build_gateway_router,
};
use http_body_util::BodyExt;
use serde_json::{Value, json};
use std::convert::Infallible;
use std::sync::Arc;
use std::time::Duration;
use tokio::net::TcpListener;
use tokio::sync::Notify;
use tower::ServiceExt;

const HTTP_ROUTES: &[&str] = &[
    "/v1/messages?beta=1",
    "/messages?beta=1",
    "/v1/messages/count_tokens?beta=1",
    "/messages/count_tokens?beta=1",
    "/v1/chat/completions?beta=1",
    "/chat/completions?beta=1",
    "/v1/completions?beta=1",
    "/completions?beta=1",
    "/v1/responses?beta=1",
    "/responses?beta=1",
    "/v1/responses/input_tokens?beta=1",
    "/responses/input_tokens?beta=1",
    "/v1beta/models/gemini-2.5-pro:generateContent?alt=json",
    "/models/gemini-2.5-pro:generateContent?alt=json",
    "/v1beta/models/gemini-2.5-pro:streamGenerateContent?alt=sse",
    "/models/gemini-2.5-pro:streamGenerateContent?alt=sse",
    "/v1beta/models/gemini-2.5-pro:countTokens?alt=json",
    "/models/gemini-2.5-pro:countTokens?alt=json",
];

#[tokio::test]
async fn usage_link_streams_requests_and_preserves_node_metadata_in_rust_modes() {
    const FIRST: &[u8] = br#"{"model":"claude-sonnet-4-6","stream":true,"messages":["#;
    const LAST: &[u8] = br#"{"role":"user","content":"usage link"}]}"#;

    for (mode, platforms) in [
        (
            DataplaneMode::Anthropic,
            DataplanePlatforms::anthropic_default(),
        ),
        (DataplaneMode::Shadow, DataplanePlatforms::off()),
        (DataplaneMode::All, DataplanePlatforms::all()),
        (DataplaneMode::Off, DataplanePlatforms::all()),
    ] {
        for &path in HTTP_ROUTES {
            let first_chunk_received = Arc::new(Notify::new());
            let node_received = Arc::clone(&first_chunk_received);
            let mock_node = Router::new().fallback(move |req: Request| {
                let node_received = Arc::clone(&node_received);
                async move {
                    let (parts, mut body) = req.into_parts();
                    let mut raw = Vec::new();
                    while let Some(frame) = body.frame().await {
                        if let Ok(data) = frame.unwrap().into_data() {
                            raw.extend_from_slice(&data);
                            node_received.notify_one();
                        }
                    }
                    (
                        StatusCode::ACCEPTED,
                        [
                            ("x-vm2api-usage-link", "1"),
                            ("x-vm2api-request-id", "usage-child-42"),
                        ],
                        Json(json!({
                            "method": parts.method.as_str(),
                            "uri": parts.uri.path_and_query().unwrap().as_str(),
                            "usage_link": parts.headers["x-vm2api-usage-link"].to_str().unwrap(),
                            "request_id": parts.headers["x-vm2api-request-id"].to_str().unwrap(),
                            "api_key": parts.headers["x-api-key"].to_str().unwrap(),
                            "body": String::from_utf8(raw).unwrap(),
                        })),
                    )
                }
            });
            let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
            let node_addr = listener.local_addr().unwrap();
            let node_task = tokio::spawn(async move {
                axum::serve(listener, mock_node).await.unwrap();
            });
            let handover = Arc::new(HandoverCoordinator::new(GatewayRole::Leader, None));
            let app = build_gateway_router(
                GatewayHttpState::new(Arc::clone(&handover), mode, node_addr.to_string(), None)
                    .with_dataplane_platforms(platforms),
            );

            // Node must see the first chunk before the caller finishes uploading the body.
            // Eager collection in either Shadow or unified dispatch would deadlock here.
            let chunks = stream::iter([Ok::<_, Infallible>(Bytes::from_static(FIRST))]).chain(
                stream::once(async move {
                    first_chunk_received.notified().await;
                    Ok::<_, Infallible>(Bytes::from_static(LAST))
                }),
            );
            let request = Request::builder()
                .method(Method::POST)
                .uri(path)
                .header("content-type", "application/json")
                .header("x-vm2api-usage-link", "1")
                .header("x-vm2api-request-id", "usage-child-42")
                .header("x-api-key", "sk-usage-link-test")
                .body(Body::from_stream(chunks))
                .unwrap();
            let (status, headers, body) = tokio::time::timeout(Duration::from_secs(5), async {
                let response = app.oneshot(request).await.unwrap();
                let (parts, body) = response.into_parts();
                let raw = body.collect().await.unwrap().to_bytes();
                (parts.status, parts.headers, raw)
            })
            .await
            .expect("negotiated request should stream directly to Node");
            node_task.abort();

            assert_eq!(
                status,
                StatusCode::ACCEPTED,
                "mode={mode:?}, platforms={platforms:?}, path={path}",
            );
            assert_eq!(headers["x-vm2api-usage-link"], "1");
            assert_eq!(headers["x-vm2api-request-id"], "usage-child-42");
            let actual: Value = serde_json::from_slice(&body).unwrap();
            assert_eq!(
                actual,
                json!({
                    "method": "POST",
                    "uri": path,
                    "usage_link": "1",
                    "request_id": "usage-child-42",
                    "api_key": "sk-usage-link-test",
                    "body": String::from_utf8([FIRST, LAST].concat()).unwrap(),
                }),
                "mode={mode:?}, platforms={platforms:?}, path={path}",
            );
            assert_eq!(handover.in_flight_count(), 0);
        }
    }
}

#[tokio::test]
async fn absent_invalid_or_duplicate_usage_link_headers_keep_default_dispatch() {
    for (mode, platforms) in [
        (
            DataplaneMode::Anthropic,
            DataplanePlatforms::anthropic_default(),
        ),
        (DataplaneMode::All, DataplanePlatforms::all()),
        (DataplaneMode::Off, DataplanePlatforms::all()),
    ] {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let node_addr = listener.local_addr().unwrap();
        let node_task = tokio::spawn(async move {
            let node =
                Router::new().fallback(|| async { (StatusCode::ACCEPTED, "node-delegated") });
            axum::serve(listener, node).await.unwrap();
        });
        let handover = Arc::new(HandoverCoordinator::new(GatewayRole::Leader, None));
        let app = build_gateway_router(
            GatewayHttpState::new(handover, mode, node_addr.to_string(), None)
                .with_dataplane_platforms(platforms),
        );

        for &path in HTTP_ROUTES {
            for values in [
                vec![],
                vec![""],
                vec!["0"],
                vec!["true"],
                vec!["01"],
                vec!["1, 1"],
                vec!["1", "1"],
                vec!["1", "0"],
            ] {
                let mut request = Request::builder().method(Method::POST).uri(path);
                for value in &values {
                    request = request.header("x-vm2api-usage-link", *value);
                }
                let response = app
                    .clone()
                    .oneshot(request.body(Body::from("{}")).unwrap())
                    .await
                    .unwrap();
                // Upstream delegates legacy Completions to Node even without usage-link.
                if path.starts_with("/v1/completions?") || path.starts_with("/completions?") {
                    assert_eq!(response.status(), StatusCode::ACCEPTED);
                    assert_eq!(
                        response.into_body().collect().await.unwrap().to_bytes(),
                        "node-delegated"
                    );
                    continue;
                }
                assert_eq!(
                    response.status(),
                    StatusCode::SERVICE_UNAVAILABLE,
                    "mode={mode:?}, platforms={platforms:?}, path={path}, headers={values:?}",
                );
                let body: Value = serde_json::from_slice(
                    &response.into_body().collect().await.unwrap().to_bytes(),
                )
                .unwrap();
                assert_eq!(
                    body["error"]["message"], "Rust unified dataplane is not initialized",
                    "mode={mode:?}, platforms={platforms:?}, path={path}, headers={values:?}",
                );
            }
        }
        node_task.abort();
    }
}
