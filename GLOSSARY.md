# Discord Analytics

Analytics about one Discord server's people and conversations, shown on a web dashboard.

## Language

### The server

**Server**:
The single Discord community this project tracks.
_Avoid_: Guild (except when talking about Discord's API)

**Server Creation Date**:
The date the Server was created on Discord; the earliest date any timeline on the dashboard starts from.
_Avoid_: Start date, launch date

### People

**Member**:
A human who is in the Server now or ever was, as far as this project has seen. Once someone is a Member they stay one, even after leaving. Includes people who never post.
_Avoid_: User, account, author (except for a specific message's author)

**Current Member**:
A Member who is in the Server right now.

**Departed Member**:
A Member who has left the Server.
_Avoid_: Ex-member, former user

**Lurker**:
A Current Member who has never posted.

**Join Date**:
The date a Member most recently joined the Server. Discord keeps only the latest join, so earlier joins are lost when someone leaves and rejoins.
_Avoid_: First join, signup date

**First Seen Date**:
The date of a Member's first message; stands in for the Join Date when that is unknown, and is always labelled as such.
_Avoid_: Join date (when it is really a first message)

### Yearly review

**Year Status**:
A person's judgement of how a Member took part in the Server during one calendar year: Active, Inactive, or Not Relevant. Each year is judged independently; a Member has at most one Year Status per year.
_Avoid_: Activity level, tag, category

**Active**:
A Year Status: the Member took part in the Server that year.

**Inactive**:
A Year Status: the Member was around that year but didn't take part.

**Not Relevant**:
A Year Status: the Member shouldn't count either way that year, for any reason (not yet joined, already left, an alt account, a short-term guest).
_Avoid_: Excluded, N/A

**Unplaced**:
A Member with no Year Status for a given year. This is not the same as Inactive.

**Status Note**:
An optional short reason attached to a Year Status, e.g. "left June 2024" or "alt of Alice".


### Rankings

**Tier List**:
A named, shared ranking of Members into Tiers, e.g. "Funniest". There can be many Tier Lists; each is judged independently.
_Avoid_: Ranking board, leaderboard (leaderboards are computed, Tier Lists are opinions)

**Tier**:
One of the fixed grades on a Tier List: S (best), A, B, C, D, E, F (worst). A Member is in at most one Tier per Tier List.
_Avoid_: Rank (that's the order inside a Tier), grade, category

**Rank**:
A Member's position within a Tier; the leftmost Member ranks highest.

**Unranked**:
A Member who is in no Tier on a given Tier List.