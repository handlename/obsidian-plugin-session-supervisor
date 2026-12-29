package supervisor

const (
	tasksSection = "タスク"  // of a project note
	holdSection  = "保留理由" // of a project note: why the user puts it on hold
)

var (
	noteAssignees = []string{"user", "agent", "external"}
	externalPair  = [2]string{"waiting", "external"}
	holdReasons   = []string{"pause", "invalid"}
	seenKeys      = []string{"status", "assignee", "ua_sha", "art_sha", "doc_shas"}
	// Sections of a project note that only the supervisor writes (or that are a fixed kanban), and the reason of a hold:
	// editing them is no project_edit.
	docSkipSections = []string{uaSection, artSection, logSection, tasksSection, holdSection}
)
