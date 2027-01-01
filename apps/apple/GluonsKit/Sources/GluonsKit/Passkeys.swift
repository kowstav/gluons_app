import AuthenticationServices
import Foundation

/// Passkeys through Apple's own sheet, in the JSON the server already checks for browsers.
public enum PasskeyCoding {
    public struct Request: Equatable, Sendable {
        public let challenge: Data
        public let host: String
        public let user: Data?
        public let userName: String?
    }

    /// Refuses a challenge for any website but this build's own.
    public static func read(_ challenge: PasskeyChallenge, host: String, enrolling: Bool) throws -> Request {
        let options = challenge.options
        let named = enrolling ? options["rp"]?["id"]?.string : options["rpId"]?.string
        guard named == host, !host.isEmpty, let bytes = options["challenge"]?.string.flatMap(decode), bytes.count >= 16 else {
            throw APIError(code: "PASSKEY_UNAVAILABLE", message: "This server's passkeys belong to another address. Sign in another way.", status: 0)
        }
        guard enrolling else { return Request(challenge: bytes, host: host, user: nil, userName: nil) }
        guard let user = options["user"]?["id"]?.string.flatMap(decode), let name = options["user"]?["name"]?.string else { throw APIError.unreadable }
        return Request(challenge: bytes, host: host, user: user, userName: name)
    }

    public static func signInProof(challenge: String, credential: Data, clientData: Data, authenticatorData: Data, signature: Data, user: Data) -> JSONValue {
        proof(challenge, credential, ["clientDataJSON": .string(encode(clientData)), "authenticatorData": .string(encode(authenticatorData)),
                                      "signature": .string(encode(signature)), "userHandle": .string(encode(user))])
    }

    public static func enrollmentProof(challenge: String, credential: Data, clientData: Data, attestation: Data) -> JSONValue {
        proof(challenge, credential, ["clientDataJSON": .string(encode(clientData)), "attestationObject": .string(encode(attestation))])
    }

    private static func proof(_ challenge: String, _ credential: Data, _ response: JSONValue) -> JSONValue {
        ["challenge_id": .string(challenge), "credential": ["id": .string(encode(credential)), "rawId": .string(encode(credential)), "type": "public-key",
                                                            "authenticatorAttachment": "platform", "clientExtensionResults": [:], "response": response]]
    }

    public static func encode(_ data: Data) -> String {
        data.base64EncodedString().replacingOccurrences(of: "+", with: "-").replacingOccurrences(of: "/", with: "_").replacingOccurrences(of: "=", with: "")
    }

    public static func decode(_ text: String) -> Data? {
        let plain = text.replacingOccurrences(of: "-", with: "+").replacingOccurrences(of: "_", with: "/")
        return Data(base64Encoded: plain + String(repeating: "=", count: (4 - plain.count % 4) % 4))
    }
}

/// Shows the system passkey sheet. Works only in a build signed with the associated domain of `host`.
@MainActor
public final class PasskeyPrompt: NSObject, ASAuthorizationControllerDelegate, ASAuthorizationControllerPresentationContextProviding {
    private var continuation: CheckedContinuation<ASAuthorization, any Error>?
    private let window: ASPresentationAnchor

    public init(window: ASPresentationAnchor) { self.window = window }

    public func signIn(_ challenge: PasskeyChallenge, host: String) async throws -> JSONValue {
        let request = try PasskeyCoding.read(challenge, host: host, enrolling: false)
        let assertion = ASAuthorizationPlatformPublicKeyCredentialProvider(relyingPartyIdentifier: host).createCredentialAssertionRequest(challenge: request.challenge)
        assertion.userVerificationPreference = .required
        guard let answer = try await perform(assertion).credential as? ASAuthorizationPlatformPublicKeyCredentialAssertion else { throw APIError.unreadable }
        return PasskeyCoding.signInProof(challenge: challenge.challengeId, credential: answer.credentialID, clientData: answer.rawClientDataJSON,
                                         authenticatorData: answer.rawAuthenticatorData, signature: answer.signature, user: answer.userID)
    }

    public func enroll(_ challenge: PasskeyChallenge, host: String) async throws -> JSONValue {
        let request = try PasskeyCoding.read(challenge, host: host, enrolling: true)
        let registration = ASAuthorizationPlatformPublicKeyCredentialProvider(relyingPartyIdentifier: host)
            .createCredentialRegistrationRequest(challenge: request.challenge, name: request.userName ?? "", userID: request.user ?? Data())
        registration.userVerificationPreference = .required
        guard let answer = try await perform(registration).credential as? ASAuthorizationPlatformPublicKeyCredentialRegistration,
              let attestation = answer.rawAttestationObject else { throw APIError.unreadable }
        return PasskeyCoding.enrollmentProof(challenge: challenge.challengeId, credential: answer.credentialID, clientData: answer.rawClientDataJSON, attestation: attestation)
    }

    private func perform(_ request: ASAuthorizationRequest) async throws -> ASAuthorization {
        guard continuation == nil else { throw CancellationError() }
        return try await withCheckedThrowingContinuation { continuation in
            self.continuation = continuation
            let controller = ASAuthorizationController(authorizationRequests: [request])
            controller.delegate = self
            controller.presentationContextProvider = self
            controller.performRequests()
        }
    }

    public func presentationAnchor(for controller: ASAuthorizationController) -> ASPresentationAnchor { window }

    public func authorizationController(controller: ASAuthorizationController, didCompleteWithAuthorization authorization: ASAuthorization) {
        continuation?.resume(returning: authorization)
        continuation = nil
    }

    public func authorizationController(controller: ASAuthorizationController, didCompleteWithError error: any Error) {
        let code = (error as? ASAuthorizationError)?.code
        // Closing the sheet is a choice, not a failure.
        continuation?.resume(throwing: code == .canceled ? CancellationError() : APIError(
            code: "PASSKEY_FAILED", message: "Your passkey didn't work here. Try again, or sign in with an email code.", status: 0))
        continuation = nil
    }
}
