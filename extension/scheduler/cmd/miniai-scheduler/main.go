// miniai-scheduler is kube-scheduler with two out-of-tree plugins compiled in:
//
//   - Coscheduling (kubernetes-sigs/scheduler-plugins): gang at the scheduler
//     layer. Pods of a PodGroup wait in Permit until minMember of them have a
//     node, then bind together; on timeout all of them are released.
//   - GangTopology (this repo): Score plugin that keeps a gang inside one rack
//     and bin-packs GPUs inside it.
//
// It runs as a *second* scheduler next to the default one; pods opt in with
// spec.schedulerName: miniai-scheduler (see config/scheduler-config.yaml).
package main

import (
	"os"

	"k8s.io/component-base/cli"
	_ "k8s.io/component-base/metrics/prometheus/clientgo"
	_ "k8s.io/component-base/metrics/prometheus/version"
	"k8s.io/kubernetes/cmd/kube-scheduler/app"
	_ "sigs.k8s.io/scheduler-plugins/apis/config/scheme"
	"sigs.k8s.io/scheduler-plugins/pkg/coscheduling"

	"github.com/vInThePrism/nano-ai-computing-platform/scheduler/pkg/gangtopology"
)

func main() {
	cmd := app.NewSchedulerCommand(
		app.WithPlugin(coscheduling.Name, coscheduling.New),
		app.WithPlugin(gangtopology.Name, gangtopology.New),
	)
	os.Exit(cli.Run(cmd))
}
