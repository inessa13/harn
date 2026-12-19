# Spec Delta

## MODIFIED Requirements

### Requirement: Publish the confirmed revision

harn SHALL atomically save the verified full commit SHA, its permanent GitHub or Bitbucket Cloud URL supplied by the configured meta-repository's GitProvider, the transition to `IMPLEMENTING`, and a pending notice to the original Telegram topic.

#### Scenario: Telegram delivery resumes after restart

- **WHEN** the service restarts after confirming the remote commit but before delivering the notice
- **THEN** it delivers the pending notice with the revision, SHA and link from SQLite

#### Scenario: The specification and code use different providers
- **WHEN** a GitHub.com or Bitbucket Cloud meta-repository receives an approved revision for a project hosted by the other provider
- **THEN** the permalink identifies the confirmed commit in the meta-repository and remains usable after the branch advances
- **AND** recovering a lost Git push response confirms the same snapshot and link without requiring PR API access
