package supervisor

import (
	"errors"
	"fmt"
	"slices"
	"strconv"
	"strings"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

// The mark the worker's own replies to PR comments start with.
const workerMark = "<sub>🤖 by session-supervisor worker</sub>"

// sv-watch reads every PR it tracks in one GraphQL request per prBatch PRs (fetchPRs). An inline comment is read through
// its review: each reply on a line makes a review of its own, so the last reviews hold the last comments.
const (
	prBatch    = 20
	prFragment = `fragment pr on PullRequest {
 title state isDraft author { __typename login } reviewDecision mergeable headRefOid baseRefName
 commits(last: 1) { nodes { commit { statusCheckRollup { contexts(first: 100) { pageInfo { hasNextPage } nodes { __typename
  ... on CheckRun { status conclusion startedAt completedAt } ... on StatusContext { context state createdAt } } } } } } }
 comments(last: 100) { nodes { fullDatabaseId publishedAt body author { __typename login } } }
 reviews(last: 50) { nodes { fullDatabaseId submittedAt body author { __typename login }
  comments(first: 100) { nodes { fullDatabaseId body } } } }
}`
)

// PR comment watch (references/queues-batches-prs.md 6.17): the three kinds of GitHub comments.
var prCommentKinds = []string{"inline", "issue", "review"}

// subscript is v[key] of a decoded answer; GitHub may answer null for almost any field.
func subscript(v any, key string) any {
	switch v := v.(type) {
	case *Obj:
		return v.At(key)
	case []any:
		py.Raise("TypeError", "list indices must be integers or slices, not str")
	case string:
		py.Raise("TypeError", "string indices must be integers, not 'str'")
	}
	py.Raise("TypeError", "'%s' object is not subscriptable", py.TypeName(v))
	return nil
}

// databaseID is int(v) of a database id, which GitHub sends as text.
func databaseID(v any) any {
	switch v := v.(type) {
	case int, py.Int:
		return v
	case bool:
		if v {
			return 1
		}
		return 0
	case float64:
		return int(v)
	case string:
		digits := py.Strip(v)
		sign := ""
		if strings.HasPrefix(digits, "-") {
			sign = "-"
		}
		digits = strings.TrimPrefix(strings.TrimPrefix(digits, sign), map[bool]string{true: "+"}[sign == ""])
		if digits == "" || strings.Trim(digits, "0123456789") != "" {
			py.Raise("ValueError", "invalid literal for int() with base 10: %s", py.Repr(v))
		}
		if digits = strings.TrimLeft(digits, "0"); digits == "" {
			return py.Int("0")
		}
		return py.Int(sign + digits)
	}
	py.Raise("TypeError", "int() argument must be a string, a bytes-like object or a real number, not '%s'", py.TypeName(v))
	return nil
}

func prComment(kind string, c, at, author any) *Obj {
	who := orEmpty(author)
	id := databaseID(subscript(c, "fullDatabaseId"))
	return py.Obj("kind", kind, "id", id, "at", at, "body", py.Dict(c).V("body"),
		"user", py.Obj("login", who.V("login"), "type", who.V("__typename")))
}

// comparePRComments orders by time, kind, and id.
func comparePRComments(a, b any) int {
	x, y := a.(*Obj), b.(*Obj)
	if at, other := x.V("at"), y.V("at"); !py.Equal(at, other) {
		s, ok1 := at.(string)
		t, ok2 := other.(string)
		if !ok1 || !ok2 {
			py.Raise("TypeError", "'<' not supported between instances of '%s' and '%s'", py.TypeName(at), py.TypeName(other))
		}
		return strings.Compare(s, t)
	}
	if d := slices.Index(prCommentKinds, x.S("kind")) - slices.Index(prCommentKinds, y.S("kind")); d != 0 {
		return d
	}
	m, _ := py.ToInt(x.V("id"))
	n, _ := py.ToInt(y.V("id"))
	switch {
	case m < n:
		return -1
	case m > n:
		return 1
	}
	return 0
}

// prFromGraphQL is one PullRequest node of prFragment with the field names of `gh pr view --json`, plus `comments`: [{kind,
// id, at, user: {login, type}, body}] by publication time. A review not submitted yet is the user's own draft: left out.
func prFromGraphQL(node *Obj) *Obj {
	var commit any = py.Obj("commit", py.NewObject())
	if nodes := subscript(node.At("commits"), "nodes"); py.Truthy(nodes) {
		switch nodes := nodes.(type) {
		case []any:
			commit = nodes[0]
		case string:
			commit = nodes[:1]
		case *Obj:
			py.Raise("KeyError", "0")
		default:
			py.Raise("TypeError", "'%s' object is not subscriptable", py.TypeName(nodes))
		}
	}
	rollup := orEmpty(orEmpty(py.Dict(subscript(commit, "commit")).V("statusCheckRollup")).V("contexts"))
	checks := []any{}
	for _, c := range py.Items(py.Or(rollup.V("nodes"), []any{})) {
		check := py.Dict(c)
		checks = append(checks, check.Copy("startedAt", py.Or(check.V("startedAt"), check.V("createdAt"))))
	}
	comments := []any{}
	for _, c := range py.Items(subscript(node.At("comments"), "nodes")) {
		at, author := subscript(c, "publishedAt"), subscript(c, "author")
		comments = append(comments, prComment("issue", c, at, author))
	}
	for _, r := range py.Items(subscript(node.At("reviews"), "nodes")) {
		at := subscript(r, "submittedAt")
		if !py.Truthy(at) {
			continue
		}
		comments = append(comments, prComment("review", r, at, subscript(r, "author")))
		// ponytail: first 100 comments of one review; page through when a review outgrows that.
		for _, c := range py.Items(subscript(subscript(r, "comments"), "nodes")) {
			comments = append(comments, prComment("inline", c, at, subscript(r, "author")))
		}
	}
	more := py.Truthy(orEmpty(rollup.V("pageInfo")).V("hasNextPage"))
	slices.SortStableFunc(comments, comparePRComments)
	return node.Copy("statusCheckRollup", checks, "more_checks", more, "comments", comments)
}

// fetchPRs is {url: PR as of prFromGraphQL, with viewer: the login of the gh user} of the PRs, read with one GraphQL
// request per prBatch PRs of a host. A PR that cannot be read is left out with a warning.
func fetchPRs(run runner, urls []string) (*Obj, error) {
	prs, hosts, byHost := py.NewObject(), []string{}, map[string][]string{}
	for i, url := range urls {
		if slices.Contains(urls[:i], url) {
			continue
		}
		host := strings.Split(url, "/")[2]
		if byHost[host] == nil {
			hosts = append(hosts, host)
		}
		byHost[host] = append(byHost[host], url)
	}
	for _, host := range hosts {
		for chunk := range slices.Chunk(byHost[host], prBatch) {
			if err := fetchChunk(run, host, chunk, prs); err != nil {
				return nil, err
			}
		}
	}
	return prs, nil
}

func fetchChunk(run runner, host string, chunk []string, prs *Obj) error {
	fields := make([]string, len(chunk))
	for i, url := range chunk {
		fields[i] = fmt.Sprintf("p%d: resource(url: %s) { ...pr }", i, py.Encode(strings.TrimRight(url, "/"), py.Default))
	}
	done, err := run("gh", "api", "graphql", "--hostname", host, "-f",
		"query=query { viewer { login }\n"+strings.Join(fields, "\n")+"\n}\n"+prFragment)
	if err != nil {
		return err
	}
	data := py.NewObject()
	if done.Stdout != "" {
		if answer, err := py.Decode(done.Stdout); err == nil {
			data = orEmpty(py.Dict(answer).V("data"))
		}
	}
	// gh exits 1 when any PR has an error, and still prints the others.
	problem := py.Strip(done.Stderr)
	if problem == "" {
		problem = "not found"
	}
	if data.Len() == 0 {
		warn("gh api graphql (%d PRs of %s): %s", len(chunk), host, problem)
		return nil
	}
	for i, url := range chunk {
		node := data.V("p" + strconv.Itoa(i))
		if !py.Truthy(node) {
			warn("%s: %s", url, problem)
			continue
		}
		var pr *Obj
		err := catching(func() (err error) { pr, err = readPR(run, url, data, subscript(data, "p"+strconv.Itoa(i))); return })
		if shown := reprOfUnreadable(err); shown != "" {
			// One such PR must not stop the others or sv-watch.
			warn("%s: unreadable answer: %s", url, shown)
			continue
		}
		if err != nil {
			return err
		}
		prs.Set(url, pr)
	}
	return nil
}

func readPR(run runner, url string, data *Obj, node any) (*Obj, error) {
	if _, ok := node.(*Obj); !ok {
		subscript(node, "commits")
	}
	pr := prFromGraphQL(node.(*Obj))
	pr.Set("viewer", subscript(subscript(data, "viewer"), "login"))
	if pr.V("more_checks") != true {
		return pr, nil
	}
	more, err := run("gh", "pr", "view", url, "--json", "statusCheckRollup")
	if err != nil {
		return nil, err
	}
	if more.Code != 0 {
		py.Raise("ValueError", "gh pr view: %s", errorOutput(more))
	}
	answer, err := py.Decode(more.Stdout)
	if err != nil {
		return nil, err
	}
	pr.Set("statusCheckRollup", subscript(answer, "statusCheckRollup"))
	return pr, nil
}

// reprOfUnreadable is repr() of an exception that a malformed answer raises, "" for another error.
func reprOfUnreadable(err error) string {
	var raised *py.Exception
	var bad *py.JSONError
	switch {
	case errors.As(err, &raised) && raised.Type == "KeyError":
		return "KeyError(" + raised.Message + ")"
	case errors.As(err, &raised):
		return raised.Type + "(" + py.Repr(raised.Message) + ")"
	case errors.As(err, &bad):
		return "JSONDecodeError(" + py.Repr(bad.Message) + ")"
	}
	return ""
}

// textOr is `v or ""` where a method of str follows.
func textOr(v any, method string) string {
	if !py.Truthy(v) {
		return ""
	}
	s, ok := v.(string)
	if !ok {
		py.Raise("AttributeError", "'%s' object has no attribute '%s'", py.TypeName(v), method)
	}
	return s
}

// classifyPRComment is "own", "others", or "" (left out) for one comment of fetchPRs. The worker posts with the user's gh
// auth, so a body starting with the worker mark is a worker's reply, not the user's comment. A marked comment of another
// person is the reply of that person's worker: answering it would let two workers answer each other without end.
func classifyPRComment(comment *Obj, login any, canWrite func(name string) (bool, error)) (string, error) {
	body, user := py.Strip(textOr(comment.V("body"), "strip")), py.Dict(comment.At("user"))
	if body == "" || strings.HasPrefix(body, workerMark) || user.S("type") == "Bot" {
		return "", nil
	}
	name := textOr(user.V("login"), "endswith")
	if strings.HasSuffix(name, "[bot]") {
		return "", nil
	}
	if py.Equal(name, login) {
		return "own", nil
	}
	if name == "" {
		return "", nil
	}
	if ok, err := canWrite(name); !ok || err != nil {
		return "", err
	}
	return "others", nil
}

// prCommentMessage is (message or nil, new seen) for one PR. seen is the publication time of the last comment handed over
// (ids do not work: a review comment gets its id when it is drafted, possibly before comments published earlier); the new
// seen covers the left-out comments too.
func prCommentMessage(taskID any, url string, comments []any, seen, login any, canWrite func(name string) (bool, error)) (any, any, error) {
	if _, ok := seen.(*Obj); ok {
		return nil, nil, fail("pr_comments_seen holds comment ids, a form removed after version 0.3.0; " +
			"set it to the time of the last handled comment")
	}
	last, _ := seen.(string)
	latest := ""
	groups := map[string][]string{}
	for _, c := range objects(comments) {
		at := c.S("at")
		if at <= last {
			continue
		}
		latest = max(latest, at)
		who, err := classifyPRComment(c, login, canWrite)
		if err != nil {
			return nil, nil, err
		}
		if who == "" {
			continue
		}
		groups[who] = append(groups[who], py.Str(c.At("kind"))+":"+py.Str(c.At("id")))
	}
	if latest == "" {
		return nil, seen, nil
	}
	if groups["own"] == nil && groups["others"] == nil {
		return nil, latest, nil
	}
	show := func(items []string) string {
		if items == nil {
			return "-"
		}
		return strings.Join(items, ",")
	}
	return fmt.Sprintf("pr-comments: %s %s own=%s others=%s seen=%s", py.Str(taskID), url, show(groups["own"]), show(groups["others"]), latest), latest, nil
}

// canWritePR reports whether name has write access to the repository of the PR. A failure that is not an answer (rate
// limit, network) is an error, so that the comment is judged again at the next poll instead of being left out for good.
func canWritePR(run runner, url, name string, perms map[[2]string]string) (bool, error) {
	parts := strings.Split(url, "/")
	host, path := parts[2], "repos/"+parts[3]+"/"+parts[4]+"/collaborators/"+name+"/permission"
	key := [2]string{host, path}
	if _, ok := perms[key]; !ok {
		done, err := run("gh", "api", "--hostname", host, path, "--jq", ".permission")
		if err != nil {
			return false, err
		}
		problem := errorOutput(done)
		refused := strings.Contains(problem, "HTTP 404") || strings.Contains(problem, "HTTP 403") && !strings.Contains(strings.ToLower(problem), "rate limit")
		if done.Code != 0 && !refused {
			return false, fail("gh api %s: %s", path, problem)
		}
		perms[key] = "none"
		if done.Code == 0 {
			perms[key] = py.Strip(done.Stdout)
		}
	}
	return slices.Contains([]string{"admin", "maintain", "write"}, perms[key]), nil
}

// prCommentPoll are the `pr-comments:` messages for sv about the new comments on the open PRs of prs (fetchPRs) that the
// user opened, for the first task not on hold when several name the PR, unless its pr_comment_watch is false
// (references/queues-batches-prs.md 6.17). memo keeps the write permissions and what was already sent, so a comment is sent
// once until sv records it in pr_comments_seen.
func prCommentPoll(state, notes, prs *Obj, run runner, memo *watchMemo) ([]string, error) {
	read, messages := map[string]bool{}, []string{}
	for _, tracked := range prStatusRows(state, notes) {
		task, url := tracked.task, tracked.row.S("url")
		pr := prs.O(url)
		if pr == nil || pr.At("state") != "OPEN" || held(task) || read[url] {
			continue
		}
		read[url] = true
		// A PR a cloud session opened may belong to a bot; its worker knows whether it is its own.
		author, viewer := orEmpty(pr.V("author")), pr.At("viewer")
		if !py.Equal(author.V("login"), viewer) && author.S("__typename") != "Bot" || task.V("pr_comment_watch") == false {
			continue
		}
		seen, last := orEmpty(task.V("pr_comments_seen")).V(url), memo.prSeen[url]
		if text, ok := seen.(string); last != nil && last != "" && (seen == nil || ok && last.(string) > text) {
			seen = last
		}
		canWrite := func(name string) (bool, error) { return canWritePR(run, url, name, memo.perms) }
		message, handled, err := prCommentMessage(task.At("id"), url, pr.L("comments"), seen, viewer, canWrite)
		if state := (*StateError)(nil); errors.As(err, &state) {
			warn("%s: %v", url, err)
			continue
		} else if err != nil {
			return nil, err
		}
		memo.prSeen[url] = handled
		if message != nil {
			messages = append(messages, message.(string))
		}
	}
	return messages, nil
}
