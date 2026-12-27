#!/usr/bin/env python3
"""Exercise the wrapper logger and cache with a host Vulkan dispatch stub."""
import os
from pathlib import Path
import subprocess
import tempfile

wrapper = Path(__file__).resolve().parents[1]
root = wrapper.parents[2]


def compile_test(tmp, code, name, *sources):
    exe = Path(tmp) / name
    subprocess.run([os.environ.get('CC', 'cc'), '-std=gnu11', '-pthread',
                    '-I'+str(root / 'include'), '-I'+str(root / 'src'),
                    '-I'+str(wrapper), *sources, '-x', 'c', '-', '-o', exe],
                   input=code, text=True, check=True)
    return exe


def test_trace():
    code = r"""
#include <pthread.h>
#include "wrapper_log.h"
static void *worker(void *arg) {
   init_wrapper_logging();
   for (int i = 0; i < 500; ++i) {
      WRAPPER_TRACE(PIPELINES, "pipeline %d", i);
      WRAPPER_TRACE(RENDERING, "draw %d", i);
   }
   return NULL;
}
int main(void) {
   pthread_t t[8];
   for (int i=0; i<8; i++) pthread_create(&t[i], NULL, worker, NULL);
   for (int i=0; i<8; i++) pthread_join(t[i], NULL);
}
"""
    with tempfile.TemporaryDirectory() as tmp:
        exe = compile_test(tmp, code, 'trace', wrapper / 'wrapper_log.c')
        for mode, budget, count in [(None, None, 0), ('0', '20', 0),
                                    ('1', None, 300), ('all', '0', 0),
                                    ('pipelines', '31', 31), ('rendering', '7', 7),
                                    ('rendering,pipelines', '133', 133)]:
            env = {'WRAPPER_LOG_FILE': 'stdout'}
            if mode:
                env['WRAPPER_TRACE'] = mode
            if budget:
                env['WRAPPER_TRACE_LINES'] = budget
            lines = subprocess.check_output([exe], env=env, text=True).splitlines()
            assert len(lines) == count
            for line in lines:
                tag, kind, n = line.split()
                assert tag == '[trace]:' and n.isdigit()
                if mode in ('pipelines', 'rendering'):
                    assert kind == ('pipeline' if mode == 'pipelines' else 'draw')
    print('PASS: trace defaults, category filters and shared 8-thread budget')


def test_cache():
    src = (wrapper / 'wrapper_pipeline_cache.c').read_text()
    code = src[src.index('#include <ctype.h>'):src.index('#include "wrapper_private.h"')]
    code += r"""
#include <assert.h>
#include <stdbool.h>
#include <vulkan/vulkan.h>
#define WRAPPER_LOG(...) ((void)0)
static int64_t os_time_get_nano(void) {return 1;}
struct physical { VkPhysicalDeviceProperties2 properties2; };
struct wrapper_device {
   struct physical *physical;
   VkDevice dispatch_handle;
   struct {
      PFN_vkGetPipelineCacheData GetPipelineCacheData;
      PFN_vkCreatePipelineCache CreatePipelineCache;
   } dispatch_table;
};
"""
    code += src[src.index('#define XXH_INLINE_ALL'):src.index('static void\nwpc_alive_marker')]
    code += 'static void wpc_start_thread_locked(struct wrapper_pipeline_cache_state *s) {}\n'
    code += src[src.index('static VkResult\nwpc_create_entry_cache'):src.index('static void\nwpc_sanitize_key')]
    code += r"""
static struct {struct wpc_vk_header h; unsigned value;} payload = {
   .h = {.header_size=sizeof(struct wpc_vk_header), .header_version=1},
};
static int incomplete, reject, creates, fail;
static VkResult get(VkDevice d, VkPipelineCache c, size_t *n, void *p) {
   if (fail) return VK_ERROR_OUT_OF_HOST_MEMORY;
   *n = sizeof(payload);
   if (p && incomplete) {incomplete--; return VK_INCOMPLETE;}
   if (p) memcpy(p, &payload, *n);
   return VK_SUCCESS;
}
static VkResult create(VkDevice d, const VkPipelineCacheCreateInfo *i,
                       const VkAllocationCallbacks *a, VkPipelineCache *c) {
   creates++;
   if (i->initialDataSize) {
      assert(i->initialDataSize == sizeof(payload));
      assert(!memcmp(i->pInitialData, &payload, sizeof(payload)));
      if (reject) return VK_ERROR_INITIALIZATION_FAILED;
   }
   *c = (VkPipelineCache)(uintptr_t)1;
   return VK_SUCCESS;
}
int main(void) {
   struct physical phys = {0};
   struct wrapper_device dev = {.physical=&phys,.dispatch_table={get,create}};
   struct wrapper_pipeline_cache_state s = {.device=&dev,.max_bytes=1024,
      .save_on_exit_only=true,.mtx=PTHREAD_MUTEX_INITIALIZER,
      .save_mtx=PTHREAD_MUTEX_INITIALIZER,.cond=PTHREAD_COND_INITIALIZER};
   struct wpc_entry *e = s.entries;
   VkPipelineCacheCreateInfo info = {.sType=VK_STRUCTURE_TYPE_PIPELINE_CACHE_CREATE_INFO};
   strcpy(e->path,"cache");
   assert(!wpc_create_entry_cache(&s,0,&info,NULL,&s.implicit_cache));
   e->dirty=true; incomplete=3;
   assert(!wpc_save_all(&s) && e->dirty && !s.saving);
   incomplete=1;
   assert(wpc_save_all(&s) && !e->dirty);
   uint64_t hash=e->saved_hash;
   payload.value=123; e->dirty=true;
   strcpy(e->path,"missing/cache");
   assert(!wpc_save_all(&s) && e->dirty && e->saved_hash==hash);
   strcpy(e->path,"cache");
   fail=1;
   assert(!wpc_save_all(&s) && e->dirty);
   fail=0;
   assert(wpc_save_all(&s) && !e->dirty && hash!=e->saved_hash);
   assert(!wpc_create_entry_cache(&s,0,&info,NULL,&s.implicit_cache));
   assert(e->saved_size==sizeof(payload));
   reject=1; creates=0;
   assert(!wpc_create_entry_cache(&s,0,&info,NULL,&s.implicit_cache));
   assert(creates==2 && !e->saved_size && !e->saved_hash);
   FILE *f=fopen("cache","w"); fputs("bad",f); fclose(f);
   creates=0;
   assert(!wpc_create_entry_cache(&s,0,&info,NULL,&s.implicit_cache));
   assert(creates==1 && !e->saved_size);
   e->dirty=true; s.max_bytes=1;
   assert(!wpc_save_all(&s) && e->dirty);
   s.max_bytes=1024;
   assert(wpc_save_all(&s) && !e->dirty);
   strcpy(s.request_path,"missing/request");
   assert(!wpc_answer_request(&s,"token") && !s.request_token[0]);
   strcpy(s.request_path,"request");
   assert(wpc_answer_request(&s,"token") && !strcmp(s.request_token,"token"));
   puts("PASS: cache retries, equal-size update, reload, rejection, corruption, limits and ACK");
}
"""
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run([compile_test(tmp, code, 'check')], cwd=tmp, check=True)


if __name__ == '__main__':
    test_trace()
    test_cache()
