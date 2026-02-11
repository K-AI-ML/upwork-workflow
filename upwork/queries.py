# upwork/queries.py
"""
GraphQL Query Definitions – Architecture Document Section 3.3.

All queries and mutations used by the application, mapped to the Upwork GraphQL API.
Query structures are derived from the Upwork API documentation provided.
"""

# ── Job Discovery (Section 3.3: marketplaceJobPostings) ──────────────────

SEARCH_JOBS = """
query SearchJobs($filter: MarketplaceJobPostingsSearchFilter, $sortAttributes: [MarketplaceJobPostingSearchSortAttribute]) {
    marketplaceJobPostingsSearch(
        marketPlaceJobFilter: $filter
        searchType: USER_JOBS_SEARCH
        sortAttributes: $sortAttributes
    ) {
        totalCount
        edges {
            node {
                id
                ciphertext
                title
                description
                amount {
                    rawValue
                    currency
                    displayValue
                }
                skills {
                    id
                    name
                    prettyName
                }
                hourlyBudgetType
                hourlyBudgetMin {
                    rawValue
                    currency
                }
                hourlyBudgetMax {
                    rawValue
                    currency
                }
                client {
                    totalHires
                    totalPostedJobs
                    totalSpent {
                        rawValue
                        currency
                    }
                    totalReviews
                    totalFeedback
                    verificationStatus
                    location {
                        country
                        city
                        timezone
                    }
                }
                totalApplicants
            }
        }
    }
}
"""

# ── Job Content Details (ciphertext for URLs) ─────────────────────────

JOB_CONTENTS = """
query JobContents($ids: [ID!]!) {
    marketplaceJobPostingsContents(ids: $ids) {
        id
        ciphertext
    }
}
"""

# ── Job Detail (activity stats + rich client info) ───────────────────

JOB_DETAIL = """
query JobDetail($id: ID!) {
    marketplaceJobPosting(id: $id) {
        id
        activityStat {
            jobActivity {
                lastClientActivity
                invitesSent
                totalInvitedToInterview
                totalHired
                totalUnansweredInvites
                totalOffered
                totalRecommended
            }
        }
        clientCompanyPublic {
            id
            country {
                name
            }
            state
            city
            timezone
            paymentVerification {
                status
            }
        }
    }
}
"""

# ── Common Entities / Taxonomy (Section 3.3: commonEntities) ─────────────

ONTOLOGY_CATEGORIES = """
query OntologyCategories {
    ontologyCategories {
        id
        preferredLabel
        subcategories {
            id
            preferredLabel
        }
    }
}
"""

ONTOLOGY_SKILLS = """
query OntologySkills($limit: Int, $offset: Int) {
    ontologySkills(limit: $limit, offset: $offset) {
        id
        preferredLabel
        altLabels
    }
}
"""

# ── Proposals (Section 3.3: submitProposal / vendorProposals) ────────────

# Note: The actual submitProposal mutation schema may differ from what's
# documented. This is the best approximation from the architecture + API docs.
SUBMIT_PROPOSAL = """
mutation SubmitProposal($input: SubmitProposalInput!) {
    submitProposal(input: $input) {
        id
        status
    }
}
"""

VENDOR_PROPOSALS = """
query VendorProposals($filter: VendorProposalFilter) {
    vendorProposals(filter: $filter) {
        edges {
            node {
                id
                marketplaceJobPosting {
                    id
                    title
                }
                terms {
                    chargeRate {
                        rawValue
                        currency
                    }
                }
                coverLetter
                status {
                    name
                }
            }
        }
    }
}
"""

# ── Offers (Section 3.3: offers) ────────────────────────────────────────

OFFERS_BY_ATTRIBUTE = """
query OffersByAttribute($searchAttribute: OfferSearchAttribute!, $id: ID!) {
    offersByAttribute(searchAttribute: $searchAttribute, id: $id) {
        edges {
            node {
                id
                title
                terms {
                    chargeRate {
                        rawValue
                        currency
                    }
                }
                jobPosting {
                    id
                    title
                }
                client {
                    name
                }
                status
            }
        }
    }
}
"""

# ── Contracts (Section 3.3: contracts) ──────────────────────────────────

CONTRACT_DETAILS = """
query ContractDetails($contractId: ID!) {
    contractDetails(id: $contractId) {
        id
        title
        status
        terms {
            chargeRate {
                rawValue
                currency
            }
            engagementType
        }
        hourlyLimits {
            weeklyLimit
        }
        company {
            name
        }
    }
}
"""

# ── Messages (Section 3.3: messages) ────────────────────────────────────

ROOM_LIST = """
query RoomList($filter: RoomListFilter) {
    roomList(filter: $filter) {
        edges {
            node {
                id
                topic
                lastStory {
                    message
                    createdDateTime
                    user {
                        name
                    }
                }
            }
        }
    }
}
"""

ROOM_STORY = """
query RoomStory($roomId: ID!, $storyId: ID!) {
    roomStory(roomId: $roomId, storyId: $storyId) {
        id
        message
        createdDateTime
        user {
            name
        }
    }
}
"""

CREATE_ROOM_STORY = """
mutation CreateRoomStory($input: RoomStoryCreateInputV2!) {
    createRoomStoryV2(input: $input) {
        id
        message
    }
}
"""

# ── Work Diary (Section 3.3: workDiaryCompany) ─────────────────────────

WORK_DIARY_COMPANY = """
query WorkDiaryCompany($companyId: ID!, $date: String!) {
    workDiaryCompany(companyId: $companyId, date: $date) {
        snapshots {
            duration
            durationInt
            task {
                id
                description
            }
            screenshots {
                url
            }
        }
    }
}
"""

# ── Time Reports (Section 3.3: timesheets) ──────────────────────────────

CONTRACT_TIME_REPORT = """
query ContractTimeReport($contractId: ID!) {
    contractTimeReport(contractId: $contractId) {
        edges {
            node {
                dateWorkedOn
                totalHoursWorked
                totalCharges
            }
        }
    }
}
"""
