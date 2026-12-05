package controller

import (
	"testing"

	batchv1 "k8s.io/api/batch/v1"
	corev1 "k8s.io/api/core/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/utils/ptr"

	miniaiv1alpha1 "github.com/vInThePrism/nano-ai-computing-platform/controllers/go-gputask/api/v1alpha1"
)

// Table-driven tests for the pure Job/Pod -> GPUTask.status mapping.
func TestDeriveStatus(t *testing.T) {
	task := &miniaiv1alpha1.GPUTask{ObjectMeta: metav1.ObjectMeta{Name: "t", Generation: 1}}
	job := func(suspend bool, conds ...batchv1.JobCondition) *batchv1.Job {
		return &batchv1.Job{
			ObjectMeta: metav1.ObjectMeta{Name: "gputask-t"},
			Spec:       batchv1.JobSpec{Suspend: ptr.To(suspend)},
			Status:     batchv1.JobStatus{Conditions: conds},
		}
	}
	pod := func(node string, phase corev1.PodPhase, schedMsg string) corev1.Pod {
		p := corev1.Pod{Spec: corev1.PodSpec{NodeName: node}, Status: corev1.PodStatus{Phase: phase}}
		if schedMsg != "" {
			p.Status.Conditions = []corev1.PodCondition{{
				Type: corev1.PodScheduled, Status: corev1.ConditionFalse, Message: schedMsg,
			}}
		}
		return p
	}

	cases := []struct {
		name       string
		job        *batchv1.Job
		pods       []corev1.Pod
		wantPhase  miniaiv1alpha1.GPUTaskPhase
		wantNode   string
		wantReason string
	}{
		{"suspended by Kueue", job(true), nil, miniaiv1alpha1.PhaseQueued, "",
			"suspended: waiting for Kueue to admit the workload"},
		{"pending in kube-scheduler", job(false),
			[]corev1.Pod{pod("", corev1.PodPending, "0/2 nodes are available: 2 Insufficient nvidia.com/gpu.")},
			miniaiv1alpha1.PhaseQueued, "",
			"Pending (kube-scheduler): 0/2 nodes are available: 2 Insufficient nvidia.com/gpu."},
		{"running", job(false), []corev1.Pod{pod("node-a", corev1.PodRunning, "")},
			miniaiv1alpha1.PhaseRunning, "node-a", ""},
		{"completed", job(false, batchv1.JobCondition{Type: batchv1.JobComplete, Status: corev1.ConditionTrue}),
			[]corev1.Pod{pod("node-a", corev1.PodSucceeded, "")}, miniaiv1alpha1.PhaseCompleted, "node-a", ""},
		{"failed", job(false, batchv1.JobCondition{Type: batchv1.JobFailed, Status: corev1.ConditionTrue,
			Reason: "BackoffLimitExceeded", Message: "x"}), nil,
			miniaiv1alpha1.PhaseFailed, "", "BackoffLimitExceeded: x"},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			st := deriveStatus(task, tc.job, tc.pods)
			if st.Phase != tc.wantPhase || st.Node != tc.wantNode || st.Reason != tc.wantReason {
				t.Fatalf("got (%s,%q,%q) want (%s,%q,%q)",
					st.Phase, st.Node, st.Reason, tc.wantPhase, tc.wantNode, tc.wantReason)
			}
			if !equalStatus(st, deriveStatus(task, tc.job, tc.pods)) {
				t.Fatal("deriveStatus must be deterministic (otherwise the controller hot-loops)")
			}
		})
	}
}

func TestBuildJobKueue(t *testing.T) {
	r := &GPUTaskReconciler{Simulate: true}
	task := &miniaiv1alpha1.GPUTask{
		ObjectMeta: metav1.ObjectMeta{Name: "t", Namespace: "miniai"},
		Spec:       miniaiv1alpha1.GPUTaskSpec{GPUs: 2, Image: "busybox", QueueName: "gpu-queue"},
	}
	j := r.buildJob(task)
	if !*j.Spec.Suspend || j.Labels[labelKueueQueue] != "gpu-queue" {
		t.Fatal("kueue-managed job must start suspended with the queue label")
	}
	if got := j.Spec.Template.Spec.Containers[0].Resources.Limits[gpuResource]; got.Value() != 2 {
		t.Fatalf("gpu limit = %v", got.String())
	}
	if len(j.Spec.Template.Spec.Tolerations) != 1 {
		t.Fatal("simulate=true must tolerate the KWOK taint")
	}
}
