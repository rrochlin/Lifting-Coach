"""The one module that knows AWS exists.

Everything else in this package takes a protocol — `SnapshotObjects`,
`MetaStore` — so the policy is testable without credentials, a network, or a
mocking library. This is where those protocols meet boto3.

**Almost no decisions live here**: if a rule can be stated here or in
`inspection.py`, it belongs in `inspection.py`. The one exception is the
conditional write in `DynamoMetaStore.write`, and it earns its place because
concurrency is a property of the storage rather than of the policy — the rule
itself is stated on the `MetaStore` protocol and `InMemoryMetaStore` implements
the same semantics, so a test proves the behaviour without proving boto3.

`boto3` is imported at call time rather than at module scope so the rest of the
package imports cleanly in an environment that doesn't have it.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Any

from .snapshots import SnapshotMeta


def _partition_key(subject: str) -> str:
    """`USER#{sub}` — the shape `terraform-infrastructure`'s tables use.

    Prefixed rather than bare so a table that later holds a second item type
    for the same user doesn't have to be migrated to make room for it.
    """
    return f"USER#{subject}"


class S3Objects:
    """Reads one snapshot, at one version.

    Nothing here writes. The phone is the only writer of a snapshot and it
    signs its own requests with credentials scoped to its own prefix, so this
    role holds `s3:GetObject` and `s3:GetObjectVersion` and nothing else. That
    is worth preserving as 2.2 adds functions: no server-side code should be
    able to modify a training log, and the cheapest way to guarantee it is for
    no server-side role to have the permission.
    """

    def __init__(self, bucket: str, client: Any | None = None) -> None:
        self._bucket = bucket
        self._client = client

    @property
    def client(self) -> Any:
        if self._client is None:
            import boto3

            self._client = boto3.client("s3")
        return self._client

    def _version(self, version_id: str) -> dict[str, str]:
        # An empty version id means the bucket wasn't versioned when the event
        # fired. Passing `VersionId=""` is an error rather than a no-op, so the
        # argument is omitted instead — the read then returns the current
        # object, which on an unversioned bucket is the only one there is.
        return {"VersionId": version_id} if version_id else {}

    def download(self, key: str, version_id: str, destination: Path) -> None:
        self.client.download_file(
            Bucket=self._bucket,
            Key=key,
            Filename=str(destination),
            ExtraArgs=self._version(version_id) or None,
        )

    def metadata(self, key: str, version_id: str) -> dict[str, str]:
        """The object's user metadata, as S3 hands it back.

        boto3 strips the `x-amz-meta-` prefix and lowercases the names. Nothing
        derived from this is trusted — the phone writes it with its own
        credentials and no signature covers it — so it carries only the device
        id, which exists to make a log line useful and decides nothing.
        """
        response = self.client.head_object(
            Bucket=self._bucket, Key=key, **self._version(version_id)
        )
        return dict(response.get("Metadata") or {})


class DynamoMetaStore:
    """`snapshotMeta` — what the bucket holds, without the file."""

    def __init__(self, table_name: str, resource: Any | None = None) -> None:
        self._table_name = table_name
        self._resource = resource
        self._table: Any | None = None

    @property
    def table(self) -> Any:
        if self._table is None:
            if self._resource is None:
                import boto3

                self._resource = boto3.resource("dynamodb")
            self._table = self._resource.Table(self._table_name)
        return self._table

    def read(self, subject: str) -> SnapshotMeta | None:
        """Not reachable from the indexer, deliberately.

        The index function's role holds `dynamodb:PutItem` and nothing else, so
        calling this there fails with `AccessDenied`. That's correct rather than
        an oversight: the indexer derives everything it writes from the object
        it was handed, so a read would only tempt something into deciding based
        on what's already recorded. It exists for 2.2 and 2.3, which run as
        different functions with their own roles.
        """
        item = self.table.get_item(Key={"pk": _partition_key(subject)}).get("Item")
        if not item:
            return None
        raw_counts = item.get("rowCounts") or {}
        return SnapshotMeta(
            subject=subject,
            key=str(item.get("key", "")),
            version_id=str(item.get("versionId", "")),
            etag=str(item.get("etag", "")),
            byte_count=int(item.get("byteCount", 0)),
            uploaded_at=str(item.get("uploadedAt", "")),
            schema_version=str(item.get("schemaVersion", "")),
            newer_than_server=bool(item.get("newerThanServer", False)),
            unrecognized_migrations=tuple(item.get("unrecognizedMigrations") or ()),
            # DynamoDB numbers come back as Decimal; a row count is an integer
            # and reporting it as `Decimal('840')` would leak the storage
            # layer's type into whatever reads this next.
            row_counts={str(k): int(v) for k, v in raw_counts.items()},
            readable=bool(item.get("readable", True)),
            problem=str(item.get("problem", "")),
            device_id=str(item.get("deviceId", "")),
        )

    def write(self, meta: SnapshotMeta) -> None:
        """Writes unless a *newer* upload is already recorded — see `MetaStore`.

        The comparison is lexicographic on the S3 event time, which is exact
        rather than approximate: those timestamps are ISO-8601 UTC in a fixed
        format, so string order is chronological order. Equal timestamps write,
        which is the right way round — a tie is two records of the same instant
        and refusing both would leave the index empty.

        Needs no permission beyond the `dynamodb:PutItem` the function already
        has; a conditional put is still a put.
        """
        from botocore.exceptions import ClientError

        try:
            self.table.put_item(
                ConditionExpression="attribute_not_exists(pk) OR uploadedAt <= :uploadedAt",
                ExpressionAttributeValues={":uploadedAt": meta.uploaded_at},
                Item={
                    "pk": _partition_key(meta.subject),
                    "key": meta.key,
                    "versionId": meta.version_id,
                    "etag": meta.etag,
                    "byteCount": Decimal(meta.byte_count),
                    "uploadedAt": meta.uploaded_at,
                    "schemaVersion": meta.schema_version,
                    "newerThanServer": meta.newer_than_server,
                    "unrecognizedMigrations": list(meta.unrecognized_migrations),
                    "rowCounts": {k: Decimal(v) for k, v in meta.row_counts.items()},
                    "readable": meta.readable,
                    "problem": meta.problem,
                    "deviceId": meta.device_id,
                },
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                raise
            # A newer upload is already indexed. This invocation did its job and
            # lost a race it was never trying to win, so it returns normally —
            # raising would make S3 retry an invocation that would lose again.

    def delete(self, subject: str) -> None:
        """`dynamodb:DeleteItem`, held by the deletion function only. Deleting
        an absent item succeeds, which is what makes a repeat harmless."""
        self.table.delete_item(Key={"pk": _partition_key(subject)})


class CognitoAccounts:
    """The user pool, through an access token rather than through IAM.

    `GetUser` and `DeleteUser` are authorised by the token itself: Cognito
    validates it — signature, expiry, revocation, and the
    `aws.cognito.signin.user.admin` scope — and IAM is never consulted. So the
    deletion role holds no Cognito permission at all, and there is no admin
    call here that could be pointed at somebody else.
    """

    #: What Cognito says when the token is the problem. Both mean "sign in
    #: again", and neither is worth a retry.
    _REFUSALS = {"NotAuthorizedException", "UserNotFoundException"}

    def __init__(self, client: Any | None = None) -> None:
        self._client = client

    @property
    def client(self) -> Any:
        if self._client is None:
            import boto3

            self._client = boto3.client("cognito-idp")
        return self._client

    def _call(self, operation: str, access_token: str) -> dict[str, Any]:
        from botocore.exceptions import ClientError

        from .accounts import InvalidToken

        try:
            return getattr(self.client, operation)(AccessToken=access_token)
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "")
            if code in self._REFUSALS:
                # The message, never the token: it's a bearer credential.
                raise InvalidToken(exc.response.get("Error", {}).get("Message", code)) from None
            raise

    def user(self, access_token: str) -> Any:
        from .accounts import AccountUser, InvalidToken

        response = self._call("get_user", access_token)
        attributes = {
            str(a.get("Name")): str(a.get("Value", "")) for a in response.get("UserAttributes") or []
        }
        if not attributes.get("sub"):
            raise InvalidToken("Cognito returned a user with no sub")
        # With `username_attributes = ["email"]` the email attribute *is* the
        # username the phone chose; `Username` is Cognito's generated id.
        return AccountUser(subject=attributes["sub"], username=attributes.get("email", ""))

    def delete(self, access_token: str) -> None:
        self._call("delete_user", access_token)


class S3Versions:
    """Deletes every version under a prefix — the only S3 deletion anywhere.

    Holds `s3:ListBucketVersions` and `s3:DeleteObjectVersion`, on the deletion
    function's role and nowhere else; the phone still has no delete permission
    of any kind (INFRA-SPEC §3.4).
    """

    #: `DeleteObjects` takes at most this many keys per call.
    _BATCH = 1000

    def __init__(self, bucket: str, client: Any | None = None) -> None:
        self._bucket = bucket
        self._client = client

    @property
    def client(self) -> Any:
        if self._client is None:
            import boto3

            self._client = boto3.client("s3")
        return self._client

    def _listed(self, prefix: str) -> list[dict[str, str]]:
        found: list[dict[str, str]] = []
        paginator = self.client.get_paginator("list_object_versions")
        for page in paginator.paginate(Bucket=self._bucket, Prefix=prefix):
            # Delete markers are versions too. Leaving them behind leaves a
            # listable trace that the account existed.
            for entry in [*(page.get("Versions") or []), *(page.get("DeleteMarkers") or [])]:
                found.append({"Key": entry["Key"], "VersionId": entry["VersionId"]})
        return found

    def delete_all(self, prefix: str) -> int:
        targets = self._listed(prefix)
        for start in range(0, len(targets), self._BATCH):
            batch = targets[start : start + self._BATCH]
            response = self.client.delete_objects(
                Bucket=self._bucket, Delete={"Objects": batch, "Quiet": True}
            )
            # `DeleteObjects` answers 200 while refusing individual keys, so a
            # permissions mistake would otherwise report success with the
            # training log still in the bucket.
            errors = response.get("Errors") or []
            if errors:
                first = errors[0]
                raise RuntimeError(
                    f"S3 refused {len(errors)} of {len(batch)} deletions: "
                    f"{first.get('Code')} {first.get('Message')}"
                )
        return len(targets)


class DynamoReplyStore:
    """`${prefix}-coach-replies` — answered coach messages, for re-delivery.

    `pk = USER#{sub}`, `sk = messageId`, with a TTL on `expiresAt`. The
    composite key is what makes account deletion one `Query` rather than a
    scan (INFRA-SPEC §13.4).
    """

    def __init__(self, table_name: str, resource: Any | None = None) -> None:
        self._table_name = table_name
        self._resource = resource
        self._table: Any | None = None

    @property
    def table(self) -> Any:
        if self._table is None:
            if self._resource is None:
                import boto3

                self._resource = boto3.resource("dynamodb")
            self._table = self._resource.Table(self._table_name)
        return self._table

    def get(self, subject: str, message_id: str) -> Any:
        from .coach import Reply

        item = self.table.get_item(
            Key={"pk": _partition_key(subject), "sk": message_id}, ConsistentRead=True
        ).get("Item")
        if not item:
            return None
        import json

        return Reply(
            id=str(item["replyId"]), text=str(item["text"]), created_at=str(item["createdAt"]),
            memory=tuple(json.loads(str(item.get("memory") or "[]"))),
            proposal=json.loads(str(item["proposal"])) if item.get("proposal") else None,
        )

    def put(self, subject: str, message_id: str, reply: Any, expires_at: int) -> None:
        import json

        self.table.put_item(
            Item={
                "pk": _partition_key(subject),
                "sk": message_id,
                "replyId": reply.id,
                "text": reply.text,
                "createdAt": reply.created_at,
                # Stored with the reply so a re-delivery carries the same
                # profile changes, which the phone applies only once.
                "memory": json.dumps(list(reply.memory)),
                "expiresAt": Decimal(expires_at),
                # The same for a proposed block: a re-delivered reply proposes
                # the same block, with the same id, so accepting it twice
                # can't make two. A 12-week program is ~100 KB, well inside
                # DynamoDB's 400 KB item.
                **({"proposal": json.dumps(reply.proposal, separators=(",", ":"))} if reply.proposal else {}),
            }
        )

    def delete_all(self, subject: str) -> int:
        from boto3.dynamodb.conditions import Key

        removed = 0
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("pk").eq(_partition_key(subject)),
            "ProjectionExpression": "pk, sk",
        }
        while True:
            page = self.table.query(**kwargs)
            with self.table.batch_writer() as batch:
                for item in page.get("Items", []):
                    batch.delete_item(Key={"pk": item["pk"], "sk": item["sk"]})
                    removed += 1
            if "LastEvaluatedKey" not in page:
                return removed
            kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def build_coach_dependencies(replies_table: str, model_id: str, region: str) -> Any:
    """The coach function's composition root."""
    from .coach import BedrockCoach
    from .handlers import CoachDeps

    import os

    from .log_source import S3SnapshotSource

    # The log tools need the bucket; without it (a function deployed before
    # its infrastructure) the coach still answers, just without the log.
    bucket = os.environ.get("SNAPSHOT_BUCKET")
    return CoachDeps(
        accounts=CognitoAccounts(),
        store=DynamoReplyStore(replies_table),
        model=BedrockCoach(model_id=model_id, region=region),
        snapshots=S3SnapshotSource(bucket) if bucket else None,
    )


def build_dependencies(bucket: str, meta_table: str) -> Any:
    """The composition root, built from the Lambda's environment."""
    from .handlers import Deps

    return Deps(objects=S3Objects(bucket), meta=DynamoMetaStore(meta_table))


class SSMAppleSecret:
    """Mints Apple's client secret from the Sign in with Apple key in SSM.

    The key and its id are §3.2's two parameters, read once per container.
    The deletion role can read exactly those two parameters and decrypt only
    through SSM (`kms:ViaService`).
    """

    def __init__(
        self, team_id: str, client_id: str, key_id_param: str, key_param: str, client: Any | None = None
    ) -> None:
        self._team_id = team_id
        self._client_id = client_id
        self._key_id_param = key_id_param
        self._key_param = key_param
        self._client = client
        self._loaded: tuple[str, str] | None = None

    def __call__(self) -> str:
        from .apple import client_secret

        if self._loaded is None:
            if self._client is None:
                import boto3

                self._client = boto3.client("ssm")
            key_id = self._client.get_parameter(Name=self._key_id_param)["Parameter"]["Value"]
            pem = self._client.get_parameter(Name=self._key_param, WithDecryption=True)["Parameter"][
                "Value"
            ]
            self._loaded = (key_id.strip(), pem)
        key_id, pem = self._loaded
        return client_secret(self._team_id, key_id, self._client_id, pem)


def build_account_dependencies(bucket: str, meta_table: str) -> Any:
    """The deletion function's composition root."""
    import os

    from .apple import AppleRevoker
    from .handlers import AccountDeps

    bundle_id = os.environ["APPLE_BUNDLE_ID"]
    replies_table = os.environ.get("COACH_REPLIES_TABLE")
    return AccountDeps(
        accounts=CognitoAccounts(),
        versions=S3Versions(bucket),
        meta=DynamoMetaStore(meta_table),
        coach_replies=DynamoReplyStore(replies_table) if replies_table else None,
        apple_grants=AppleRevoker(
            client_id=bundle_id,
            secret=SSMAppleSecret(
                team_id=os.environ["APPLE_TEAM_ID"],
                client_id=bundle_id,
                key_id_param=os.environ["APPLE_KEY_ID_PARAM"],
                key_param=os.environ["APPLE_PRIVATE_KEY_PARAM"],
            ),
        ),
    )
