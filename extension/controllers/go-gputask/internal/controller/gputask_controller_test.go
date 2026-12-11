/*
Copyright 2026.

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0

Unless required by applicable law or agreed to in writing, software
distributed under the License is distributed on an "AS IS" BASIS,
WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
See the License for the specific language governing permissions and
limitations under the License.
*/

package controller

import (
	"context"
	"k8s.io/client-go/tools/events"

	. "github.com/onsi/ginkgo/v2"
	. "github.com/onsi/gomega"
	"k8s.io/apimachinery/pkg/api/errors"
	"k8s.io/apimachinery/pkg/types"
	"sigs.k8s.io/controller-runtime/pkg/reconcile"

	batchv1 "k8s.io/api/batch/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"

	miniaiv1alpha1 "github.com/vInThePrism/nano-ai-computing-platform/controllers/go-gputask/api/v1alpha1"
)

var _ = Describe("GPUTask Controller", func() {
	Context("When reconciling a resource", func() {
		const (
			resourceName      = "test-resource"
			resourceNamespace = "default"
		)

		ctx := context.Background()

		typeNamespacedName := types.NamespacedName{
			Name:      resourceName,
			Namespace: resourceNamespace,
		}
		gputask := &miniaiv1alpha1.GPUTask{}

		BeforeEach(func() {
			By("creating the custom resource for the Kind GPUTask")
			err := k8sClient.Get(ctx, typeNamespacedName, gputask)
			if err != nil && errors.IsNotFound(err) {
				resource := &miniaiv1alpha1.GPUTask{
					ObjectMeta: metav1.ObjectMeta{
						Name:      resourceName,
						Namespace: resourceNamespace,
					},
					Spec: miniaiv1alpha1.GPUTaskSpec{GPUs: 2, Image: "busybox:1.36"},
				}
				Expect(k8sClient.Create(ctx, resource)).To(Succeed())
			}
		})

		AfterEach(func() {
			// TODO(user): Cleanup logic after each test, like removing the resource instance.
			resource := &miniaiv1alpha1.GPUTask{}
			err := k8sClient.Get(ctx, typeNamespacedName, resource)
			Expect(err).NotTo(HaveOccurred())

			By("Cleanup the specific resource instance GPUTask")
			Expect(k8sClient.Delete(ctx, resource)).To(Succeed())
		})
		It("should successfully reconcile the resource", func() {
			By("Reconciling the created resource")
			recorder := events.NewFakeRecorder(10)
			controllerReconciler := &GPUTaskReconciler{
				Client:   k8sClient,
				Scheme:   k8sClient.Scheme(),
				Recorder: recorder,
			}

			_, err := controllerReconciler.Reconcile(ctx, reconcile.Request{
				NamespacedName: typeNamespacedName,
			})
			Expect(err).NotTo(HaveOccurred())

			By("creating an owned Job that requests the GPUs")
			job := &batchv1.Job{}
			Expect(k8sClient.Get(ctx, types.NamespacedName{
				Name: "gputask-" + resourceName, Namespace: resourceNamespace,
			}, job)).To(Succeed())
			Expect(job.OwnerReferences).To(HaveLen(1))
			Expect(job.OwnerReferences[0].Kind).To(Equal("GPUTask"))
			gpus := job.Spec.Template.Spec.Containers[0].Resources.Limits["nvidia.com/gpu"]
			Expect(gpus.Value()).To(BeEquivalentTo(2))

			By("reporting the task as queued until its pod runs")
			Expect(k8sClient.Get(ctx, typeNamespacedName, gputask)).To(Succeed())
			Expect(gputask.Status.Phase).To(Equal(miniaiv1alpha1.PhaseQueued))
			Expect(gputask.Status.JobName).To(Equal(job.Name))

			By("recording one Event for the Job and one for the phase change")
			Expect(recorder.Events).To(Receive(ContainSubstring("JobCreated")))
			Expect(recorder.Events).To(Receive(And(ContainSubstring("Queued"), ContainSubstring("New -> Queued"))))

			By("being idempotent: a second reconcile changes nothing and emits nothing")
			_, err = controllerReconciler.Reconcile(ctx, reconcile.Request{NamespacedName: typeNamespacedName})
			Expect(err).NotTo(HaveOccurred())
			Expect(recorder.Events).NotTo(Receive())
		})
	})
})
