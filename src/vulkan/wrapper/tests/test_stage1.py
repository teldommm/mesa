#!/usr/bin/env python3
"""Host regressions for the Vulkan wrapper. No Android driver required."""
import subprocess
import tempfile
from test_trace_cache import compile_test, wrapper


def section(name, start, end):
    text = (wrapper / name).read_text()
    i = text.index(start)
    return text[i:text.index(end, i)]


def test_bcn():
    code = r"""
#include <assert.h>
#define XXH_INLINE_ALL
#include "util/xxhash.h"
#include "wrapper_bcn_cache.h"
int main(void) {
   struct bcn_disk_cache c = {.dir=open(".", O_DIRECTORY|O_RDONLY), .limit=48};
   const char *names[] = {"0000000000000001.bcn", "0000000000000002.bcn",
                          "0000000000000003.bcn", "0000000000000004.bcn"};
   char src[8]="abcdefg", dst[8];
   fclose(fopen("unrelated.bcn","w"));
   for (int i=0; i<3; i++)
      assert(bcn_cache_store(&c,names[i],src,8));
   struct timespec times[2] = {{1,0},{1,0}};
   assert(!utimensat(c.dir,names[0],times,0));
   assert(bcn_cache_store(&c,names[3],src,8));
   assert(access(names[0],F_OK) && !access("unrelated.bcn",F_OK));
   assert(bcn_cache_load(c.dir,names[3],dst,8) && !memcmp(src,dst,8));
   assert(!bcn_cache_load(c.dir,names[3],dst,7));
   int fd = open(names[3],O_WRONLY);
   assert(pwrite(fd,"x",1,9)==1);
   close(fd);
   assert(!bcn_cache_load(c.dir,names[3],dst,8));
   assert(bcn_cache_store(&c,names[3],src,8));
   assert(bcn_cache_load(c.dir,names[3],dst,8));
   c.reserve = 1ULL<<60;
   assert(!bcn_cache_store(&c,names[0],src,8));
   c.reserve=0; c.limit=15;
   assert(!bcn_cache_store(&c,names[0],src,8));
   assert(access(".pending",F_OK));
   close(c.dir);
}
"""
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run([compile_test(tmp, code, 'bcn')], cwd=tmp, check=True)
    print('PASS: BCn checksum, eviction, reserve, oversize, isolation and repair')


def test_trace_history():
    code = r"""
#include <assert.h>
#include <stdbool.h>
#include "wrapper_log.h"
#define vk_find_struct_const(chain, name) find(chain, VK_STRUCTURE_TYPE_##name)
static const void *find(const void *p, VkStructureType t) {
   for (const VkBaseInStructure *s=p; s; s=s->pNext)
      if (s->sType==t) return s;
   return NULL;
}
""" + section('wrapper_pipeline_cache.c', 'static void\ntrace_graphics_info',
              'VKAPI_ATTR VkResult VKAPI_CALL') + r"""
int main(void) {
   init_wrapper_logging();
   VkFormat colors[2]={VK_FORMAT_R8G8B8A8_UNORM, VK_FORMAT_B8G8R8A8_UNORM};
   VkPipelineRenderingCreateInfo r={.sType=VK_STRUCTURE_TYPE_PIPELINE_RENDERING_CREATE_INFO,
      .colorAttachmentCount=2, .pColorAttachmentFormats=colors};
   VkPipelineRasterizationStateCreateInfo rs={0};
   VkPipelineShaderStageCreateInfo stage={.stage=VK_SHADER_STAGE_VERTEX_BIT};
   VkGraphicsPipelineCreateInfo ci={.pNext=&r,.pRasterizationState=&rs,
      .stageCount=1,.pStages=&stage};
   trace_graphics_info(&ci,0);
   for (int i=0;i<6;i++) WRAPPER_TRACE(RENDERING,"event %d",i);
   assert(wrapper_trace_result(VK_TIMEOUT,"timeout")==VK_TIMEOUT);
   assert(wrapper_trace_result(VK_ERROR_DEVICE_LOST,"wait")==VK_ERROR_DEVICE_LOST);
   wrapper_trace_result(VK_ERROR_DEVICE_LOST,"duplicate");
}
"""
    with tempfile.TemporaryDirectory() as tmp:
        exe = compile_test(tmp, code, 'history', wrapper / 'wrapper_log.c')
        env = dict(WRAPPER_LOG_FILE='stdout')
        assert not subprocess.check_output([exe], env=env)
        env.update(WRAPPER_TRACE_HISTORY='1', WRAPPER_TRACE_HISTORY_SIZE='3')
        lines = subprocess.check_output([exe], env=env, text=True).splitlines()
        assert len(lines) == 4 and 'at wait' in lines[0]
        assert [x.split()[-1] for x in lines[1:]] == ['3','4','5']
        env.update(WRAPPER_TRACE='pipelines', WRAPPER_TRACE_LINES='2')
        out = subprocess.check_output([exe], env=env, text=True)
        assert 'color[1]=44' in out and 'dynamic=1 colors=2 first=37' in out
        assert out.count('[history]') == 4 and out.count('[trace]') == 2
    print('PASS: dynamic rendering, history wrap, loss-only flush and trace budget')


def test_extensions():
    code = r"""
#include <assert.h>
#include <stdbool.h>
#include <string.h>
#include <vulkan/vulkan.h>
#define VK_DEVICE_EXTENSION_COUNT 4
struct vk_device_extension_table {
   union {
      struct { bool EXT_load_store_op_none, KHR_load_store_op_none,
                    EXT_robustness2, KHR_robustness2; };
      bool extensions[4];
   };
};
static const struct vk_device_extension_table wrapper_device_extensions, wrapper_filter_extensions;
static const VkExtensionProperties vk_device_extensions[]={
   {VK_EXT_LOAD_STORE_OP_NONE_EXTENSION_NAME}, {VK_KHR_LOAD_STORE_OP_NONE_EXTENSION_NAME}};
struct physical {struct vk_device_extension_table base_supported_extensions;};
struct wrapper_device {
   struct physical *physical;
   struct {struct vk_device_extension_table enabled_extensions;} vk;
};
#define WRAPPER_LOG(...) ((void)0)
#define debug_get_bool_option(name, def) allow
""" + section('wrapper_device.c','static void\nadd_extension(', '/* Extensions the wrapper') + r"""
int main(void) {
   for (int mask=0; mask<8; ++mask) {
      bool ext=mask&1, khr=mask&2, allow=mask&4;
      struct physical p={.base_supported_extensions={
         .EXT_load_store_op_none=ext,.KHR_load_store_op_none=khr}};
      struct vk_device_extension_table visible=p.base_supported_extensions, *exts=&visible;
""" + section('wrapper_physical_device.c','   if (!exts->KHR_load_store_op_none',
              '   /* EXT and KHR use') + r"""
      assert(visible.KHR_load_store_op_none==(khr || (ext && allow)));
      if (!visible.KHR_load_store_op_none) continue;
      struct wrapper_device d={.physical=&p};
      d.vk.enabled_extensions.KHR_load_store_op_none=true;
      const char *names[4]; uint32_t count=0;
      wrapper_filter_enabled_extensions(&d,&count,names);
      assert(count==1 && !strcmp(names[0],vk_device_extensions[khr].extensionName));
      if (ext && !khr) {
         d.vk.enabled_extensions.EXT_load_store_op_none=true; count=0;
         wrapper_filter_enabled_extensions(&d,&count,names);
         assert(count==1);
      }
   }
}
"""
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run([compile_test(tmp, code, 'ext')], check=True)
    print('PASS: native, EXT alias, opt-out, unsupported and deduplication')


if __name__ == '__main__':
    test_bcn()
    test_trace_history()
    test_extensions()
