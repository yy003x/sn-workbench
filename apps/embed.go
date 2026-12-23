// Package apps 是服务层 Go module 的根包，只负责内嵌默认配置和执行器注册表。
package apps

import _ "embed"

// DefaultsYAML 是内置的默认配置（conf/defaults.yaml）。
//
//go:embed conf/defaults.yaml
var DefaultsYAML []byte

// AgentsYAML 是内置的执行器注册表（conf/agents.yaml）。
//
//go:embed conf/agents.yaml
var AgentsYAML []byte
