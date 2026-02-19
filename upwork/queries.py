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
                publishedDateTime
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
                relevance {
                    effectiveCandidates
                    recommendedEffectiveCandidates
                    uniqueImpressions
                    hoursInactive
                }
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
            applicationsBidStats {
                avgRateBid {
                    rawValue
                    currency
                }
                minRateBid {
                    rawValue
                    currency
                }
                maxRateBid {
                    rawValue
                    currency
                }
                avgInterviewedRateBid {
                    rawValue
                    currency
                }
            }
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

# Fallback query without bid stats (if OAuth scope doesn't cover applicationsBidStats)
JOB_DETAIL_BASIC = """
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

# WARNING: submitProposal is NOT listed in the Upwork GraphQL mutations docs.
# The API docs mention "Submit Proposal (coming)" in permissions, indicating
# this endpoint is not yet publicly available. Calling it will likely fail with
# "Field 'submitProposal' doesn't exist on type 'Mutation'".
# Kept here for future use if/when Upwork releases it.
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

# Offers query — schema from introspection:
# offersByAttribute(filter: SearchOffersInput!) -> OfferList { offers: [Offer] }
# SearchOffersInput: id! (freelancer ID), searchAttribute! (FREELANCER), states, limit, page
# Offer: id, title, state, job { id title ciphertext }, client { name },
#         offerTerms { hourlyTerms { rate { rawValue currency } } fixedPriceTerm { budget { rawValue currency } } }
OFFERS_BY_ATTRIBUTE = """
query OffersByAttribute($filter: SearchOffersInput!) {
    offersByAttribute(filter: $filter) {
        offers {
            id
            title
            description
            state
            type
            messageToContractor
            job {
                id
            }
            client {
                name
            }
            offerTerms {
                hourlyTerms {
                    rate {
                        rawValue
                        currency
                    }
                    weeklyHoursLimit
                }
                fixedPriceTerm {
                    budget {
                        rawValue
                        currency
                    }
                }
                expectedStartDate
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
query RoomList($filter: RoomFilter) {
    roomList(filter: $filter) {
        totalCount
        edges {
            node {
                id
                topic
                roomType
                roomName
                favorite
                contractId
                offerIds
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
query ContractTimeReport($filter: TimeReportFilter) {
    contractTimeReport(filter: $filter) {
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
