# 0025 Product images and object storage

- Status: Implemented (b7b43f9)
- Date: 2026-11-30

## Context

Sellers need several photos per product, and the website needs them at phone and desktop sizes.
Uploads are untrusted files from the internet. Members-only products must stay private: their
images must not be reachable by anyone who is not allowed to see the product, and must not be
guessable.

## Decision

### Storage

- An `ObjectStore` port in the platform kernel (`put`, `get`, `delete`), with a memory adapter
  (tests) and an S3 adapter that signs requests with AWS Signature V4 using `hmac` and `hashlib`
  from the standard library over `httpx`. Decided autonomously: no AWS SDK; the four calls Haatly
  needs are small, and the adapter is tested against a real S3 server.
- `HAATLY_OBJECT_STORE` selects the adapter; staging and production refuse `memory` and refuse S3
  without an access key and secret. `haatly-bucket` creates the bucket if it is missing (used by
  `./tasks.ps1 up` and as a one-shot service in both compose files).
- Decided autonomously: development and the optional production `local-s3` profile run
  **SeaweedFS** (`chrislusf/seaweedfs:4.54`, Apache-2.0), not MinIO. On 2026-11-30 every MinIO
  image reference tried (`minio/minio:latest`, two release tags, `quay.io/minio/minio`) could not
  be pulled: MinIO stopped publishing community images. SeaweedFS speaks the same S3 API, uses
  about 64 MiB idle, and takes its credentials from a config file that
  `docker/seaweedfs/start-seaweedfs.sh` writes from `HAATLY_S3_ACCESS_KEY` and
  `HAATLY_S3_SECRET_KEY` at start. Production may instead point `HAATLY_S3_ENDPOINT` at any
  S3-compatible service and leave the profile off.

### Processing

- `POST /v1/seller/products/{id}/images` takes the raw file (`image/jpeg`, `image/png` or
  `image/webp`), at most 5 MB; the route reads the body with a cap, and Caddy allows 6 MB on that
  path only (1 MB everywhere else).
- The file type is decided by magic bytes, never by the header or name, and Pillow opens it with
  only that decoder. The size is checked from the header before decoding: at most 40 megapixels,
  10 000 px per side, and at least 200 px per side. Pillow's decompression-bomb warning is an
  error.
- The image is turned upright from its EXIF orientation, converted to RGB (RGBA when it has
  transparency), and re-encoded as WebP (quality 80) at 320, 640 and 1280 px wide, never upscaled.
  Re-encoding drops EXIF, GPS and every other metadata block.
- Pillow runs in a worker thread, so a large photo does not stall the event loop.

### Consistency (rule 5)

- Processing happens before any transaction. Transaction 1 checks the product belongs to the
  seller's store, enforces at most 8 images, and inserts the row as `uploading` with a random key.
  The three renditions are written to the object store with no transaction open. Transaction 2
  marks the row `ready`.
- If the store fails, the request answers 503 and the row stays `uploading`. A sweep job (every
  30 minutes, `SYSTEM`) marks uploads older than an hour `deleting` and queues a delete job.
- Deleting marks the row `deleting` and queues `catalog.delete_image` in the same transaction. The
  job runs in the uploading seller's tenant context (rule 6), deletes the objects, then the row.
  Deleting a missing object is not an error, so the job can run twice.

### Privacy and serving

- Object keys are `products/<key>/<width>.webp`, where `<key>` is 24 random bytes (192 bits,
  URL-safe base64), not the row id.
- Images are served by the app at `/media/<key>/<width>.webp`, same origin. Every request reads
  the row under row-level security: a `ready` image is visible to the system, to its own store's
  seller, and to anyone who can read the product (active, store live, public or the reader is an
  active member). Anything else answers 404, the same as a key that does not exist.
- Responses are `Cache-Control: private, max-age=86400` with `nosniff` and a sandbox CSP, so no
  shared cache keeps a members-only image, and the service worker does not cache them (ADR on the
  PWA).
- Decided autonomously: no CDN for now. A CDN would serve images without the row-level check;
  members-only images would need signed URLs. Same-origin serving is enough for launch volumes.
- Found while testing: a seller could reference another store's active public product when adding
  a variant or image, because the storefront read policy lets every seller read it; the insert
  then failed its foreign key and answered 500. Seller paths now require the product's store to be
  the seller's own (`own_product`), and answer 404.

## Consequences

- Image bytes pass through the API process. Each image response costs one indexed query and one
  object-store read; browsers cache them for a day.
- Removing an image is eventually consistent: it disappears at once (the row leaves `ready`), and
  the bytes are deleted by the job.
