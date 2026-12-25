package main

// Live Info privacy projection. These are the fields actually consumed by
// backend/athlete_pages/live_info.py and standings.py, plus competition
// descriptors and the documented result/qualification codes. Unknown source
// keys (including contact details, licence numbers and full DOBs) never cross
// the agent-to-panel boundary. The original source bytes are not changed.

import (
	"bytes"
	"encoding/json"
	"fmt"
	"regexp"
	"strconv"
	"strings"
	"time"
)

var sourceDetailPath = regexp.MustCompile(`^/(entries|results|heats/byid|pointscores|records)/[0-9]+$`)
var splitDistance = regexp.MustCompile(`^[0-9]+(?:\.[0-9]+)?\s*[mM]?$`)
var splitTime = regexp.MustCompile(`^(?:[0-9:. (),+\-]+|[A-Z][A-Z0-9_-]{0,9})$`)

var nestedSourceFields = map[string]bool{
	"sessions": true, "events": true, "heats": true,
	"entries": true, "results": true, "athletes": true,
	"agegroup": true, "agegroups": true, "heatinfo": true,
	"splits": true, "categories": true, "teams": true,
	"medals": true, "meet": true, "records": true,
}

func allowedObject(raw json.RawMessage, fields ...string) (map[string]json.RawMessage, error) {
	obj, err := object(raw, "projected item")
	if err != nil {
		return nil, err
	}
	result := make(map[string]json.RawMessage, len(fields))
	for _, key := range fields {
		if v, ok := obj[key]; ok {
			trim := bytes.TrimSpace(v)
			if !nestedSourceFields[key] && len(trim) > 0 && (trim[0] == '{' || trim[0] == '[') {
				return nil, fmt.Errorf("%w: malformed scalar field %s", ErrIncomplete, key)
			}
			result[key] = v
		}
	}
	return result, nil
}

func projectArray(raw json.RawMessage, fn func(json.RawMessage) (json.RawMessage, error)) (json.RawMessage, error) {
	items, err := array(raw, "projection array")
	if err != nil {
		return nil, err
	}
	projected := make([]json.RawMessage, 0, len(items))
	for _, item := range items {
		value, err := fn(item)
		if err != nil {
			return nil, err
		}
		projected = append(projected, value)
	}
	return json.Marshal(projected)
}

func projectObject(raw json.RawMessage, fields ...string) (json.RawMessage, error) {
	selected, err := allowedObject(raw, fields...)
	if err != nil {
		return nil, err
	}
	return json.Marshal(selected)
}

func projectList(raw json.RawMessage, fields ...string) (json.RawMessage, error) {
	return projectArray(raw, func(item json.RawMessage) (json.RawMessage, error) {
		return projectObject(item, fields...)
	})
}

func nestedList(obj map[string]json.RawMessage, field string,
	fn func(json.RawMessage) (json.RawMessage, error)) error {
	if raw, ok := obj[field]; ok {
		value, err := projectArray(raw, fn)
		if err != nil {
			return fmt.Errorf("%w: malformed %s: %v", ErrIncomplete, field, err)
		}
		obj[field] = value
	}
	return nil
}

func projectHeatInfo(raw json.RawMessage) (json.RawMessage, error) {
	return projectObject(raw, "key", "code", "time")
}

func projectHeatListing(raw json.RawMessage) (json.RawMessage, error) {
	item, err := allowedObject(raw, "id", "code", "status", "time", "heatinfo")
	if err != nil {
		return nil, err
	}
	if info, ok := item["heatinfo"]; ok && !bytes.Equal(bytes.TrimSpace(info), []byte("null")) {
		item["heatinfo"], err = projectHeatInfo(info)
		if err != nil {
			return nil, err
		}
	}
	return json.Marshal(item)
}

func projectEvent(raw json.RawMessage) (json.RawMessage, error) {
	event, err := allowedObject(raw, "id", "eid", "number", "gender", "stroke",
		"round", "distance", "isrelay", "date", "time", "agegroup", "agegroups", "heats")
	if err != nil {
		return nil, err
	}
	if group, ok := event["agegroup"]; ok && !bytes.Equal(bytes.TrimSpace(group), []byte("null")) {
		event["agegroup"], err = projectObject(group, "name", "agemin", "agemax")
		if err != nil {
			return nil, err
		}
	}
	if ids, ok := event["agegroups"]; ok {
		values, err := array(ids, "event.agegroups")
		if err != nil {
			return nil, err
		}
		for _, v := range values {
			if !numericID.MatchString(str(v)) {
				return nil, fmt.Errorf("%w: invalid agegroup ID", ErrIncomplete)
			}
		}
	}
	if err := nestedList(event, "heats", projectHeatListing); err != nil {
		return nil, err
	}
	return json.Marshal(event)
}

func projectEventInSession(raw json.RawMessage) (json.RawMessage, error) {
	event, err := allowedObject(raw, "id", "status", "official", "heats")
	if err != nil {
		return nil, err
	}
	if err := nestedList(event, "heats", projectHeatListing); err != nil {
		return nil, err
	}
	return json.Marshal(event)
}

func projectSession(raw json.RawMessage) (json.RawMessage, error) {
	session, err := allowedObject(raw, "id", "number", "date", "day", "name", "time",
		"course", "lanemin", "lanemax", "events")
	if err != nil {
		return nil, err
	}
	if err := nestedList(session, "events", projectEventInSession); err != nil {
		return nil, err
	}
	return json.Marshal(session)
}

func projectAthlete(raw json.RawMessage) (json.RawMessage, error) {
	// Retain only the year, never the full birthday. Existing birthday-bearing
	// source data from Splash is ISO 8601 YYYY-MM-DD or null.
	a, err := allowedObject(raw, "id", "clubid", "firstname", "lastname")
	if err != nil {
		return nil, err
	}
	full, err := object(raw, "athlete")
	if err != nil {
		return nil, err
	}
	if born := str(full["birthdate"]); born != "" {
		parsed, err := time.Parse("2006-01-02", born)
		if err != nil || parsed.Format("2006-01-02") != born {
			return nil, fmt.Errorf("%w: malformed athlete birthdate", ErrIncomplete)
		}
		a["birthyear"] = json.RawMessage(strconv.Itoa(parsed.Year()))
	} else if year := str(full["birthyear"]); year != "" {
		n, err := strconv.Atoi(year)
		if err != nil || n < 1800 || n > time.Now().Year()+1 {
			return nil, fmt.Errorf("%w: malformed athlete birthyear", ErrIncomplete)
		}
		a["birthyear"] = json.RawMessage(strconv.Itoa(n))
	}
	return json.Marshal(a)
}

func projectStart(raw json.RawMessage) (json.RawMessage, error) {
	// Free text result notes and participant contact fields are deliberately
	// excluded. IDs, status/qualification, timing, ranking and relay references
	// are needed to reconstruct the published athlete schedule.
	entry, err := allowedObject(raw, "id", "athleteid", "clubid", "uniqueid", "heatid",
		"lane", "place", "entrytime", "swimtime", "status", "qualcode", "points",
		"splits", "nametext", "clubtext", "teamnumber", "athletes")
	if err != nil {
		return nil, err
	}
	if err := nestedList(entry, "athletes", func(item json.RawMessage) (json.RawMessage, error) {
		return projectObject(item, "id", "position")
	}); err != nil {
		return nil, err
	}
	if splits, ok := entry["splits"]; ok && !bytes.Equal(bytes.TrimSpace(splits), []byte("null")) {
		// Split keys are distance labels and values cumulative/segment times.
		// Reject non-text values, preventing nested unknown private metadata.
		values, err := object(splits, "result splits")
		if err != nil {
			return nil, err
		}
		for distance, value := range values {
			if !splitDistance.MatchString(distance) {
				delete(values, distance) // unknown source metadata is never sent
				continue
			}
			var timeText string
			if json.Unmarshal(value, &timeText) != nil || len(distance) > 24 ||
				len(timeText) > 200 || !splitTime.MatchString(timeText) {
				return nil, fmt.Errorf("%w: invalid result split", ErrIncomplete)
			}
		}
		entry["splits"], err = json.Marshal(values)
		if err != nil {
			return nil, err
		}
	}
	return json.Marshal(entry)
}

func projectResultGroup(raw json.RawMessage) (json.RawMessage, error) {
	group, err := allowedObject(raw, "id", "results")
	if err != nil {
		return nil, err
	}
	if err := nestedList(group, "results", projectStart); err != nil {
		return nil, err
	}
	return json.Marshal(group)
}

func projectTableTeam(raw json.RawMessage) (json.RawMessage, error) {
	team, err := allowedObject(raw, "name", "place", "points", "medals")
	if err != nil {
		return nil, err
	}
	if medals, found := team["medals"]; found {
		var counts []int
		if json.Unmarshal(medals, &counts) != nil {
			return nil, fmt.Errorf("%w: invalid medal counts", ErrIncomplete)
		}
	}
	return json.Marshal(team)
}

func projectTableCategory(raw json.RawMessage) (json.RawMessage, error) {
	category, err := allowedObject(raw, "name", "teams")
	if err != nil {
		return nil, err
	}
	if err := nestedList(category, "teams", projectTableTeam); err != nil {
		return nil, err
	}
	return json.Marshal(category)
}

func projectRecord(raw json.RawMessage) (json.RawMessage, error) {
	row, err := allowedObject(raw, "name", "firstname", "lastname", "clubname",
		"swimtime", "agetext", "recordname", "meet")
	if err != nil {
		return nil, err
	}
	if meet, ok := row["meet"]; ok && !bytes.Equal(bytes.TrimSpace(meet), []byte("null")) {
		row["meet"], err = projectObject(meet, "date", "name")
		if err != nil {
			return nil, err
		}
	}
	return json.Marshal(row)
}

func projectResource(path string, raw json.RawMessage) (json.RawMessage, error) {
	switch path {
	case "/globals":
		meet, err := allowedObject(raw, "name", "city", "number", "course", "ismulticourse", "sessions")
		if err != nil {
			return nil, err
		}
		if err := nestedList(meet, "sessions", func(session json.RawMessage) (json.RawMessage, error) {
			return projectObject(session, "number", "date", "time", "course", "name", "lanemin", "lanemax")
		}); err != nil {
			return nil, err
		}
		return json.Marshal(meet)
	case "/athletes":
		return projectArray(raw, projectAthlete)
	case "/clubs":
		return projectList(raw, "id", "name")
	case "/agegroups", "/events":
		all, err := object(raw, path)
		if err != nil {
			return nil, err
		}
		out := make(map[string]json.RawMessage)
		for id, row := range all {
			if id == "buildnr" || id == "lastupdate" {
				continue
			}
			if !numericID.MatchString(id) {
				// The dynamic map may gain unrelated metadata in later builds.
				// Known event IDs stay numeric; never forward unknown extras.
				continue
			}
			if path == "/events" {
				out[id], err = projectEvent(row)
			} else {
				out[id], err = projectObject(row, "id", "name", "agemin", "agemax")
			}
			if err != nil {
				return nil, err
			}
		}
		return json.Marshal(out)
	case "/events/bysession":
		data, err := allowedObject(raw, "sessions")
		if err != nil {
			return nil, err
		}
		if err := nestedList(data, "sessions", projectSession); err != nil {
			return nil, err
		}
		return json.Marshal(data)
	case "/pointscores", "/records":
		return projectList(raw, "id", "name")
	case "/medals":
		data, err := allowedObject(raw, "categories")
		if err != nil {
			return nil, err
		}
		if err := nestedList(data, "categories", projectTableCategory); err != nil {
			return nil, err
		}
		return json.Marshal(data)
	}
	if !sourceDetailPath.MatchString(path) {
		return nil, fmt.Errorf("%w: unknown resource path %s", ErrIncomplete, path)
	}
	if strings.HasPrefix(path, "/entries/") {
		data, err := allowedObject(raw, "id", "status", "official", "entries")
		if err != nil {
			return nil, err
		}
		if err := nestedList(data, "entries", projectStart); err != nil {
			return nil, err
		}
		return json.Marshal(data)
	}
	if strings.HasPrefix(path, "/results/") {
		data, err := allowedObject(raw, "id", "status", "official", "agegroups")
		if err != nil {
			return nil, err
		}
		if err := nestedList(data, "agegroups", projectResultGroup); err != nil {
			return nil, err
		}
		return json.Marshal(data)
	}
	if strings.HasPrefix(path, "/heats/byid/") {
		data, err := allowedObject(raw, "id", "eventid", "code", "time", "status", "official", "heatinfo", "entries", "results")
		if err != nil {
			return nil, err
		}
		if info, ok := data["heatinfo"]; ok && !bytes.Equal(bytes.TrimSpace(info), []byte("null")) {
			data["heatinfo"], err = projectHeatInfo(info)
			if err != nil {
				return nil, err
			}
		}
		if err := nestedList(data, "entries", projectStart); err != nil {
			return nil, err
		}
		if err := nestedList(data, "results", projectStart); err != nil {
			return nil, err
		}
		return json.Marshal(data)
	}
	if strings.HasPrefix(path, "/pointscores/") {
		data, err := allowedObject(raw, "id", "name", "categories")
		if err != nil {
			return nil, err
		}
		if err := nestedList(data, "categories", projectTableCategory); err != nil {
			return nil, err
		}
		return json.Marshal(data)
	}
	data, err := allowedObject(raw, "id", "name", "records")
	if err != nil {
		return nil, err
	}
	if err := nestedList(data, "records", projectRecord); err != nil {
		return nil, err
	}
	return json.Marshal(data)
}

func projectResources(source map[string]json.RawMessage) (map[string]json.RawMessage, error) {
	result := make(map[string]json.RawMessage, len(source))
	for path, raw := range source {
		projected, err := projectResource(path, raw)
		if err != nil {
			return nil, fmt.Errorf("%w: project %s: %v", ErrIncomplete, path, err)
		}
		result[path] = projected
	}
	return result, nil
}
