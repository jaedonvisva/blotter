import { Config } from '@remotion/cli/config';

Config.setPublicDir('../data/video/footage'); // footage and music come straight from the capture step
Config.setBrowserExecutable('/Applications/Google Chrome.app/Contents/MacOS/Google Chrome');
Config.setVideoImageFormat('jpeg');
Config.setJpegQuality(95);
Config.setCrf(18);
Config.setOverwriteOutput(true);
