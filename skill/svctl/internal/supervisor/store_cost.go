package supervisor

import (
	"io/fs"
	"math"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"

	"github.com/handlename/obsidian-plugin-session-supervisor/skill/svctl/internal/py"
)

// USD per million tokens: (input, cache read, output); a cache write costs 1.25 (5 minutes) or 2 (1 hour) times the input.
// From https://platform.claude.com/docs/en/about-claude/pricing and .../models/overview, read on 2026-12-25. Only sessions
// without a total of Claude Code use it (state-schema.md, Agent cost): add a new model here, or its cost stays unknown.
var modelPrices = map[string][3]float64{
	"claude-fable-5-2": {8, 0.2, 40}, "claude-fable-5-1": {10, 0.25, 50}, "claude-fable-5": {10, 1, 50},
	"claude-opus-5-6": {4, 0.2, 20}, "claude-opus-5-5": {4, 0.2, 20}, "claude-opus-5": {5, 0.5, 25},
	"claude-opus-4-8": {5, 0.5, 25}, "claude-opus-4-7": {5, 0.5, 25}, "claude-opus-4-6": {5, 0.5, 25},
	"claude-opus-4-5":   {5, 0.5, 25},
	"claude-sonnet-5-6": {2, 0.1, 10}, "claude-sonnet-5-5": {2, 0.1, 10}, "claude-sonnet-5": {2, 0.2, 10},
	"claude-sonnet-4-6": {3, 0.3, 15}, "claude-sonnet-4-5": {3, 0.3, 15},
	"claude-haiku-5-5": {0.1, 0.01, 0.5}, "claude-haiku-4-5": {1, 0.1, 5},
}

// longPromptPrices is {model: (prompt tokens, factor)}: a request with a longer prompt costs factor times as much.
var longPromptPrices = map[string][2]float64{"claude-haiku-5-5": {100_000, 5}}

var fastModeModels = []string{"claude-fable-5-2", "claude-opus-5-6", "claude-opus-5-5", "claude-opus-5"}

// These are variables, because Go multiplies constants exactly and Python does not.
var fastModeFactor, usInferenceFactor, webSearchUSD = 2.0, 1.1, 0.01

var agentCostText = map[string]map[string]string{
	"ja": {"head": "agent_cost を記録できませんでした: {reasons}", "cloud": "クラウドのセッションの transcript はこのマシンにありません",
		"transcript": "transcript が見つからないか、読めません", "usage": "transcript に使用量の記録がありません",
		"price": "{model} の価格が分かりません", "earlier": "再開前の作業の費用が記録されていません"},
	"en": {"head": "agent_cost was not recorded: {reasons}", "cloud": "the transcript of a cloud session is not on this machine",
		"transcript": "its transcript is missing or cannot be read", "usage": "its transcript has no usage record",
		"price": "the price of {model} is unknown", "earlier": "the cost of the work before the reopening is not recorded"},
}

var (
	modelDateRE = py.Compile(`-\d{8}$`)
	costRE      = py.Compile(`\d+(\.\d+)?`)
)

// toNumber is `v or 0` in arithmetic.
func toNumber(v any) float64 {
	if !py.Truthy(v) {
		return 0
	}
	switch v := v.(type) {
	case bool:
		return 1
	case int:
		return float64(v)
	case py.Int:
		f, _ := strconv.ParseFloat(string(v), 64)
		return f
	case float64:
		return v
	}
	py.Raise("TypeError", "a number is needed, not '%s'", py.TypeName(v))
	return 0
}

// requestCost is the USD of one API response by its usage; ok is false when its model or speed has no known price.
func requestCost(message *Obj) (usd float64, ok bool) {
	usage := py.Dict(message.At("usage"))
	name, isText := py.Or(message.V("model"), "").(string)
	if !isText {
		py.Raise("TypeError", "expected string or bytes-like object, got '%s'", py.TypeName(message.V("model")))
	}
	model := name
	if m := modelDateRE.Search(name); m != nil && !strings.HasSuffix(name, "\n") {
		model = name[:m.Start(0)]
	}
	price, known := modelPrices[model]
	speed := usage.V("speed")
	fast := speed == "fast"
	if !known || fast && !slices.Contains(fastModeModels, model) || !py.In(speed, nil, "standard", "fast") {
		return 0, false
	}
	fresh, read := toNumber(usage.V("input_tokens")), toNumber(usage.V("cache_read_input_tokens"))
	written := toNumber(usage.V("cache_creation_input_tokens"))
	hour := toNumber(dictOrEmpty(usage.V("cache_creation")).V("ephemeral_1h_input_tokens"))
	// Each product is converted, so that Go does not fuse it with a later addition, which would round differently.
	writes := float64((written-hour)*1.25) + float64(hour*2)
	usd = (float64(fresh*price[0]) + float64(read*price[1]) + float64(writes*price[0]) + float64(toNumber(usage.V("output_tokens"))*price[2])) / 1e6
	if long, ok := longPromptPrices[model]; ok && fresh+read+written > long[0] {
		usd *= long[1]
	}
	factor := 1.0
	if fast {
		factor = fastModeFactor
	}
	if usage.V("inference_geo") == "us" {
		factor *= usInferenceFactor
	}
	usd = float64(usd * factor)
	searches := toNumber(dictOrEmpty(usage.V("server_tool_use")).V("web_search_requests"))
	return usd + float64(searches*webSearchUSD), true
}

// responses is {message id: message} of the API responses in transcript lines, keyed by the repr of the id. A response
// spans several lines with the same id; the last one has its final usage.
func responses(lines []string) *Obj {
	found := py.NewObject()
	for _, line := range lines {
		if !strings.Contains(line, `"assistant"`) {
			continue
		}
		v, err := py.Decode(line)
		if err != nil {
			continue
		}
		entry, _ := v.(*Obj)
		message := entry.O("message")
		if entry.V("type") != "assistant" || message.O("usage") == nil || message.V("model") == "<synthetic>" {
			continue
		}
		id := py.Or(message.V("id"), entry.V("uuid"))
		switch id.(type) {
		case []any, *Obj:
			py.Raise("TypeError", "unhashable type: '%s'", py.TypeName(id))
		}
		found.Set(py.ReprV(id), message)
	}
	return found
}

// transcriptLines are the lines of a file with every invalid byte replaced.
func transcriptLines(path string) ([]string, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	return strings.Split(py.Newlines.Replace(strings.ToValidUTF8(string(data), "\uFFFD")), "\n"), nil
}

// subagentTranscripts are the *.jsonl files at any depth below the directory, in the order of Python's paths.
func subagentTranscripts(dir string) []string {
	var found []string
	filepath.WalkDir(dir+"/", func(path string, entry fs.DirEntry, err error) error {
		if err == nil && path != dir+"/" && strings.HasSuffix(entry.Name(), ".jsonl") {
			found = append(found, path)
		}
		return nil // a folder that cannot be read has no files
	})
	slices.SortFunc(found, func(a, b string) int { return slices.Compare(strings.Split(a, "/"), strings.Split(b, "/")) })
	return found
}

// costGap says why the cost of a session is unknown.
type costGap struct {
	reason string
	model  any
}

// sessionCost is (USD, estimated) of a finished session with its subagents, or the gap. Claude Code writes the session's
// running total as a `cost-state` line when it exits; without one that covers the whole session (a crash, a model Claude
// Code has no price for), the cost is estimated from the usage of each response.
func sessionCost(path string) (usd any, estimated bool, gap *costGap, err error) {
	lines, err := transcriptLines(path)
	if err != nil {
		return nil, false, nil, err
	}
	stem := strings.TrimSuffix(py.Base(path), ".jsonl")
	var total *Obj
	var before, since []string
	for _, line := range lines {
		if strings.Contains(line, `"cost-state"`) {
			v, _ := py.Decode(line)
			if entry, _ := v.(*Obj); entry.V("type") == "cost-state" && (!entry.Has("sessionId") || entry.V("sessionId") == stem) {
				total, before, since = entry, append(before, since...), nil
			}
		} else if strings.Contains(line, `"assistant"`) {
			since = append(since, line)
		}
	}
	usd = total.V("totalCostUSD")
	_, float := usd.(float64)
	known := (float || py.IsInt(usd)) && toNumber(usd) >= 0 && !py.Truthy(total.V("hasUnknownModelCost"))
	if known && responses(since).Len() == 0 {
		return usd, false, nil, nil
	}
	found := responses(append(before, since...))
	for _, sub := range subagentTranscripts(strings.TrimSuffix(path, ".jsonl")) {
		lines, err := transcriptLines(sub)
		if err != nil {
			return nil, false, nil, err
		}
		found.Update(responses(lines))
	}
	if found.Len() == 0 {
		return nil, false, &costGap{reason: "usage"}, nil
	}
	var costs []float64
	for _, id := range found.Keys() {
		cost, ok := requestCost(found.O(id))
		if !ok {
			if gap == nil {
				gap = &costGap{"price", found.O(id).V("model")}
			}
			continue
		}
		costs = append(costs, cost)
	}
	if gap != nil {
		return nil, false, gap, nil
	}
	// A total written before the session went on is still a lower bound.
	if sum := pySum(costs); !known || toNumber(usd) <= sum {
		usd = sum
	}
	return usd, true, nil, nil
}

// pySum is sum() of Python 3.12 and later, which compensates the rounding errors (Neumaier).
func pySum(values []float64) float64 {
	sum, lost := 0.0, 0.0
	for _, x := range values {
		t := sum + x
		if math.Abs(sum) >= math.Abs(x) {
			lost += (sum - t) + x
		} else {
			lost += (x - t) + sum
		}
		sum = t
	}
	if lost != 0 && !math.IsInf(lost, 0) && !math.IsNaN(lost) {
		return sum + lost
	}
	return sum
}

// workerGap is a costGap with its worker.
type workerGap struct {
	worker string
	costGap
}

// taskCost is the cost of the workers of a finished task, each session counted once. With a gap the sum is incomplete.
func taskCost(task, workers *Obj) (usd float64, estimated bool, gaps []workerGap) {
	var counted []any
	for _, id := range itemsAt(task, "worker_ids") {
		wid := py.Str(id)
		worker := dictOrEmpty(workers.V(wid))
		sid, observed := worker.V("session_id"), observedState(worker)
		if !py.Truthy(sid) || observed == "none" || py.In(sid, counted...) {
			continue
		}
		counted = append(counted, sid)
		if worker.V("runtime") == "cloud" {
			gaps = append(gaps, workerGap{wid, costGap{reason: "cloud"}})
			continue
		}
		path, err := transcriptPath(py.Str(py.Or(worker.V("cwd"), "")), py.Str(sid))
		if err != nil {
			// A launch given up as missing never started: it left neither a transcript nor a report.
			if observed != "missing" || py.Truthy(worker.V("last_report")) {
				gaps = append(gaps, workerGap{wid, costGap{reason: "transcript"}})
			}
			continue
		}
		cost, guess, gap := readSessionCost(path)
		if gap != nil {
			gaps = append(gaps, workerGap{wid, *gap})
			continue
		}
		usd, estimated = usd+cost, estimated || guess
	}
	return usd, estimated, gaps
}

// readSessionCost is sessionCost for commit: the transcript format is internal to Claude Code, and a change of it must
// not stop commit.
func readSessionCost(path string) (usd float64, estimated bool, gap *costGap) {
	defer func() {
		if problem := recover(); problem != nil {
			e, ok := problem.(*py.Exception)
			if !ok || !slices.Contains([]string{"TypeError", "ValueError", "AttributeError"}, e.Type) {
				panic(problem)
			}
			usd, estimated, gap = 0, false, &costGap{reason: "transcript"}
		}
	}()
	cost, estimated, gap, err := sessionCost(path)
	if err != nil {
		return 0, false, &costGap{reason: "transcript"}
	}
	return toNumber(cost), estimated, gap
}

// agentCostChanges is (props, log text or nil) for the note of a task that moves to history. A reopened task (`art_from`)
// adds the cost of its new workers to the value of the note.
func agentCostChanges(task, workers, props *Obj, lang string) (*Obj, any) {
	none := py.NewObject()
	if !slices.ContainsFunc(itemsAt(task, "worker_ids"), func(id any) bool {
		worker := dictOrEmpty(workers.V(py.Str(id)))
		return py.Truthy(worker.V("session_id")) && observedState(worker) != "none"
	}) {
		return none, nil
	}
	recorded := func(key string) bool { return !py.In(props.V(key), nil, "") }
	reopened := task.Has("art_from")
	if recorded("agent_cost") && !reopened {
		return none, nil
	}
	// The frontmatter reader gives numbers as text.
	m := costRE.FullMatch(py.Str(props.V("agent_cost")))
	usd, estimated, gaps := taskCost(task, workers)
	texts := agentCostText[lang]
	var reasons []string
	for _, gap := range gaps {
		reasons = append(reasons, gap.worker+" ("+strings.ReplaceAll(texts[gap.reason], "{model}", py.Str(gap.model))+")")
	}
	if reopened && m == nil {
		reasons = append(reasons, texts["earlier"])
	}
	if reasons != nil {
		cleared := py.NewObject()
		for _, k := range []string{"agent_cost", "agent_cost_estimated"} {
			if recorded(k) {
				cleared.Set(k, nil)
			}
		}
		return cleared, strings.ReplaceAll(texts["head"], "{reasons}", strings.Join(reasons, ", "))
	}
	if usd == 0 {
		return none, nil
	}
	if m != nil {
		earlier, _ := strconv.ParseFloat(m.Group(0), 64)
		usd += earlier
	}
	rounded, _ := strconv.ParseFloat(strconv.FormatFloat(usd, 'f', 2, 64), 64)
	changes := py.Obj("agent_cost", rounded)
	if estimated {
		changes.Set("agent_cost_estimated", true)
	}
	return changes, nil
}
