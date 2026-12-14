import Foundation
import LiftingCoachCloud
import LiftingCoachModel
import LiftingCoachPersistence

/// The phase 2 backend: Cognito for identity, S3 for the snapshot.
///
/// Composes the pieces in `LiftingCoachCloud` — native Sign in with Apple into
/// the user pool, token refresh, identity-pool credentials, signed S3 requests,
/// account deletion — and owns the state
/// between them: the tokens (Keychain) and the current AWS credentials
/// (memory only; they last an hour and are cheap to re-mint).
///
/// An actor because uploads fire from background triggers while the lifter may
/// be signing in or out on Profile, and a token refresh racing a sign-out must
/// not write the old tokens back.
actor CognitoBackend: BackendClient {
    private let userPool: UserPoolAuth
    private let identityPool: IdentityPool
    private let bucket: SnapshotBucket
    private let deletion: AccountDeletion
    private let coach: CoachClient
    private let tokenStore: TokenStore
    private let deviceID: String

    private var tokens: CognitoTokens?
    private var credentials: AWSCredentials?

    /// Set for the whole of an account deletion. Uploads are refused while it
    /// is, and `currentSession` reads as signed out, so `SnapshotSync` stops
    /// before exporting anything.
    private var isDeletingAccount = false
    /// PUTs that have started and not answered. Actor methods interleave at
    /// every `await`, so an upload can be mid-flight when deletion begins; the
    /// deletion waits for it, or that upload would land after the versions
    /// were removed and recreate the snapshot of an account that's gone.
    private var uploadsInFlight = 0

    init(config: CloudConfig = .production, deviceID: String, tokenStore: TokenStore = TokenStore()) {
        userPool = UserPoolAuth(config: config)
        identityPool = IdentityPool(config: config)
        bucket = SnapshotBucket(config: config)
        deletion = AccountDeletion(config: config)
        coach = CoachClient(config: config)
        self.tokenStore = tokenStore
        self.deviceID = deviceID
        tokens = tokenStore.load()
    }

    nonisolated var isAvailable: Bool { true }

    // MARK: Auth

    func signIn(with apple: AppleCredential) async throws -> AuthSession {
        let signedIn = try await userPool.signIn(apple)
        let claims = try IDTokenClaims(jwt: signedIn.idToken)
        tokens = signedIn
        credentials = nil
        tokenStore.save(signedIn)
        return AuthSession(subject: claims.subject, email: signedIn.displayEmail)
    }

    /// Local only. There's no browser session to clear — sign-in is Apple's
    /// native sheet — and the refresh token simply stops being held, so the
    /// next sign-in is a fresh one.
    func signOut() async {
        tokens = nil
        credentials = nil
        tokenStore.clear()
    }

    var currentSession: AuthSession? {
        guard !isDeletingAccount, let tokens, let claims = try? IDTokenClaims(jwt: tokens.idToken) else { return nil }
        return AuthSession(subject: claims.subject, email: tokens.displayEmail)
    }

    // MARK: Account deletion

    func deleteAccount(confirmedWith apple: AppleCredential) async throws -> String {
        guard let shown = currentSession?.subject else { throw CloudError.notSignedIn }
        isDeletingAccount = true
        defer { isDeletingAccount = false }

        // Sign in again with the confirmation: proves it's the same account and
        // gives a fresh access token for the server to verify.
        let fresh = try await userPool.signIn(apple)
        let subject = try IDTokenClaims(jwt: fresh.idToken).subject
        guard subject == shown else { throw AccountDeletionError.differentAccount }
        tokens = fresh
        credentials = nil
        tokenStore.save(fresh)

        // Apple's sheet took seconds, so this is normally already zero.
        var waited = 0
        while uploadsInFlight > 0, waited < 300 {
            try await Task.sleep(for: .milliseconds(100))
            waited += 1
        }

        let aws = try await identityPool.credentials(idToken: fresh.idToken)
        try await deletion.delete(
            accessToken: fresh.accessToken, appleAuthorizationCode: apple.authorizationCode, credentials: aws
        )

        tokens = nil
        credentials = nil
        tokenStore.clear()
        return subject
    }

    // MARK: Snapshot

    func uploadSnapshot(
        _ snapshot: SnapshotExporter.Snapshot,
        condition: SnapshotSync.UploadCondition
    ) async throws -> String {
        guard !isDeletingAccount else { throw CloudError.notSignedIn }
        uploadsInFlight += 1
        defer { uploadsInFlight -= 1 }
        let (subject, credentials) = try await authorised()
        // Re-checked after the await: a deletion may have begun while the
        // credentials were being minted.
        guard !isDeletingAccount else { throw CloudError.notSignedIn }
        let body = try Data(contentsOf: snapshot.url)
        let precondition: WritePrecondition = switch condition {
        case .firstUpload: .noExistingObject
        case .unchangedSince(let etag): .unchangedSince(etag: etag)
        case .overwrite: .overwrite
        }
        do {
            return try await bucket.put(
                body, subject: subject, precondition: precondition,
                deviceID: deviceID, credentials: credentials
            )
        } catch CloudError.cloudCopyChanged {
            throw SnapshotConflict()
        }
    }

    func latestSnapshot() async throws -> SnapshotDescriptor? {
        let (subject, credentials) = try await authorised()
        return try await bucket.head(subject: subject, credentials: credentials).map(Self.descriptor)
    }

    @discardableResult
    func downloadSnapshot(to destination: URL) async throws -> SnapshotDescriptor {
        let (subject, credentials) = try await authorised()
        let (data, remote) = try await bucket.get(subject: subject, credentials: credentials)
        try data.write(to: destination, options: .atomic)
        return Self.descriptor(remote)
    }

    // MARK: Coach

    nonisolated func fetchDrafts() async throws -> [CoachDraft] {
        throw BackendError.notImplementedUntilPhase2
    }

    nonisolated func resolveDraft(_ id: String, as resolution: DraftResolution) async throws {
        throw BackendError.notImplementedUntilPhase2
    }

    func sendCoachMessage(
        id: String, text: String, history: [CoachOutbox.Turn], context: CoachOutbox.Context
    ) async throws -> CoachOutbox.Reply {
        let credentials: AWSCredentials
        do {
            (_, credentials) = try await authorised()
        } catch CloudError.notSignedIn, CloudError.signInExpired {
            throw CoachOutbox.Refusal.signInRequired
        } catch {
            throw CoachOutbox.Refusal.unavailable
        }
        // `authorised()` has just refreshed the tokens if they were near
        // expiry, so this access token is good for the call.
        guard let accessToken = tokens?.accessToken else { throw CoachOutbox.Refusal.signInRequired }
        do {
            let reply = try await coach.send(
                messageID: id, text: text,
                history: history.map { CoachClient.Turn(role: $0.role == .lifter ? "user" : "assistant", text: $0.text) },
                memory: context.memory.map {
                    CoachClient.MemoryEntry(id: $0.id, category: $0.category.rawValue, text: $0.text, source: $0.source.rawValue)
                },
                today: context.today,
                timeZone: context.timeZone,
                accessToken: accessToken, credentials: credentials
            )
            return CoachOutbox.Reply(
                id: reply.id, text: reply.text, createdAt: reply.createdAt,
                memoryChanges: reply.memory.compactMap { change in
                    CoachMemoryChange.Operation(rawValue: change.op).map {
                        CoachMemoryChange(op: $0, id: change.id, category: change.category, text: change.text)
                    }
                },
                proposal: reply.proposal.map {
                    CoachProposal(
                        id: $0.id, name: $0.name, rationale: $0.rationale, summary: $0.summary,
                        sourceBlockID: $0.sourceBlockID, fromWeek: $0.fromWeek, throughWeek: $0.throughWeek,
                        startDate: $0.startDate, program: String(decoding: $0.program, as: UTF8.self)
                    )
                }
            )
        } catch CoachClient.Failure.signInRequired {
            throw CoachOutbox.Refusal.signInRequired
        } catch CoachClient.Failure.rejected(let detail) {
            throw CoachOutbox.Refusal.rejected(detail)
        } catch {
            throw CoachOutbox.Refusal.unavailable
        }
    }

    // MARK: Credentials

    /// The subject and a usable set of AWS credentials, renewing whichever has
    /// lapsed. A refresh token that has itself expired signs the lifter out —
    /// monthly, by design (INFRA-SPEC D3) — and the error says to sign in again.
    private func authorised() async throws -> (String, AWSCredentials) {
        guard var current = tokens else { throw CloudError.notSignedIn }

        // Five minutes of margin: an upload of a megabyte over cellular can
        // outlast a token that was valid when it started.
        let margin: TimeInterval = 300
        if current.expiresAt.timeIntervalSinceNow < margin {
            guard let refreshToken = current.refreshToken else { throw CloudError.signInExpired }
            do {
                current = try await userPool.refresh(refreshToken)
                current.displayEmail = tokens?.displayEmail
            } catch CloudError.signInExpired {
                await signOut()
                throw CloudError.signInExpired
            }
            // Re-check: a sign-out while the refresh was in flight wins.
            guard tokens != nil else { throw CloudError.notSignedIn }
            tokens = current
            credentials = nil
            tokenStore.save(current)
        }

        let subject = try IDTokenClaims(jwt: current.idToken).subject
        if let credentials, credentials.expiration.timeIntervalSinceNow > margin {
            return (subject, credentials)
        }
        let fresh = try await identityPool.credentials(idToken: current.idToken)
        credentials = fresh
        return (subject, fresh)
    }

    private static func descriptor(_ remote: RemoteSnapshot) -> SnapshotDescriptor {
        SnapshotDescriptor(etag: remote.etag, byteCount: remote.byteCount, uploadedAt: remote.lastModified)
    }
}
