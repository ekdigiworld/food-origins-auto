
import os
import json
import html
import shutil
import asyncio
import argparse
import subprocess
import urllib.request
import requests
import edge_tts
import fal_client
from openai import OpenAI

# Initialize OpenAI client
client = OpenAI(api_key=os.environ.get("OPENAI_API_KEY"))

# Customize your channel handle here (used for watermark & outro)
CHANNEL_HANDLE = "@FoodOriginsDaily"
HISTORY_FILE = "history.txt"

# Map dropdown model names to Fal.ai endpoints
MODEL_ENDPOINTS = {
    "kling-1.6-pro": "fal-ai/kling-video/v1.6/pro/text-to-video",
    "wan-2.1-i2v": "fal-ai/wan-t2v",
    "luma-ray-2": "fal-ai/luma-dream-machine/ray-2",
}


def load_history():
    """Reads all previously covered topics from history.txt."""
    if not os.path.exists(HISTORY_FILE):
        return []
    with open(HISTORY_FILE, "r", encoding="utf-8") as f:
        return [line.strip() for line in f if line.strip()]


def save_to_history(topic):
    """Appends the newly used topic to history.txt."""
    with open(HISTORY_FILE, "a", encoding="utf-8") as f:
        f.write(f"{topic}\n")


def pick_daily_topic(format_type, past_topics):
    """Picks a brand-new food origin topic while strictly avoiding past_topics."""
    style_hint = (
        "a punchy, surprising single-food fact (e.g. 'Why Pretzels are shaped like praying arms' or 'How Nachos were invented in 1943')"
        if format_type == "short"
        else "a deep-dive historical journey of an iconic global dish or spice (e.g. 'The 3,000-Year Bloody History of Black Pepper & The Spice Trade' or 'How Ancient Roman Garum Became Modern Ketchup')"
    )

    avoid_list = "\n".join(f"- {t}" for t in past_topics[-150:]) if past_topics else "None yet"
    prompt = f"""
    Suggest 1 fascinating, historically accurate 'Did You Know: Food Origins' topic for a {format_type} video.
    Focus on {style_hint}.

    CRITICAL RULE: Do NOT repeat or overlap with any of these previously covered topics:
    {avoid_list}

    Return ONLY the new topic title as plain text (no quotes, no extra words).
    """
    response = client.chat.completions.create(
        model="gpt-4o-mini",
        messages=[{"role": "user", "content": prompt}],
        temperature=0.95,
    )
    return response.choices[0].message.content.strip()


def generate_food_origin_package(food_topic, format_type):
    """Generates a 30s Short (6 scenes) or 90s Long video (18 scenes) with viral metadata."""
    if format_type == "long":
        duration_desc = "90-second YouTube deep-dive documentary"
        word_count = "210-230 words"
        scene_count = 18
        outro = f"Subscribe to {CHANNEL_HANDLE} for more culinary history."
    else:
        duration_desc = "30-second YouTube Short & Instagram Reel"
        word_count = "70-80 words"
        scene_count = 6
        outro = f"Follow {CHANNEL_HANDLE} for more hidden food history."

    prompt = f"""
    You are the producer for '{CHANNEL_HANDLE}', a viral 'Did You Know: Food Origins' channel.
    Topic: '{food_topic}'

    Create a {duration_desc} package:
    1. Narration ({word_count} total):
       - MUST open with an intriguing 'Did you know...' hook.
       - Explore the historical era, geography, and surprising twists behind this food.
       - MUST end with the exact outro: '{outro}'
    2. Visual Prompts (EXACTLY {scene_count} scenes, 5 seconds each):
       - Alternate between rich historical environments and mouth-watering macro culinary cinematography.
       - Do NOT put text/words inside image prompts.
    3. Social Metadata:
       - Viral Title (under 60 chars, strong curiosity gap)
       - Engaging Description (2-3 sentences)
       - 8 high-reach hashtags

    Return ONLY valid JSON:
    {{
      "narration": "Full voiceover script here.",
      "scenes": [
        "Scene 1 prompt...",
        "... ({scene_count} prompts total)"
      ],
      "title": "Viral title here",
      "description": "Description here.",
      "hashtags": "#foodhistory #didyouknow #foodorigins #culinaryhistory #foodfacts #history #foodie #didyouknowfacts"
    }}
    """
    response = client.chat.completions.create(
        model="gpt-4o-mini",
        messages=[{"role": "user", "content": prompt}],
        response_format={"type": "json_object"},
    )
    return json.loads(response.choices[0].message.content)


async def generate_voiceover(text, output_audio, output_subs):
    """Generates free British documentary voiceover and synced captions via Edge-TTS."""
    communicate = edge_tts.Communicate(text, "en-GB-RyanNeural", rate="+5%")
    submaker = edge_tts.SubMaker()

    with open(output_audio, "wb") as file:
        async for chunk in communicate.stream():
            if chunk["type"] == "audio":
                file.write(chunk["data"])
            elif chunk["type"] == "WordBoundary":
                submaker.feed(chunk)

    with open(output_subs, "w", encoding="utf-8") as file:
        file.write(submaker.get_srt())


def generate_ai_clip(prompt, aspect_ratio, model_key, index, total):
    """Calls Fal.ai to generate a 5-second AI video clip."""
    endpoint = MODEL_ENDPOINTS.get(model_key, MODEL_ENDPOINTS["wan-2.1-i2v"])
    styled_prompt = (
        f"{prompt}, warm golden hour lighting, rich textures, "
        f"cinematic 35mm food documentary style, 4k"
    )
    print(f"Generating scene {index + 1}/{total} ({aspect_ratio})...")

    result = fal_client.subscribe(
        endpoint,
        arguments={
            "prompt": styled_prompt,
            "aspect_ratio": aspect_ratio,
            "duration": "5",
        },
    )
    video_url = result["video"]["url"]
    raw_clip_path = f"temp/raw_clip_{index}.mp4"
    norm_clip_path = f"temp/clip_{index}.mp4"
    urllib.request.urlretrieve(video_url, raw_clip_path)

    # Normalize resolution, framerate, and pixel format so concat never fails
    target_size = "1080:1920" if aspect_ratio == "9:16" else "1920:1080"
    subprocess.run(
        [
            "ffmpeg", "-y",
            "-i", raw_clip_path,
            "-vf", f"scale={target_size}:force_original_aspect_ratio=increase,crop={target_size},fps=30,format=yuv420p",
            "-an",
            "-c:v", "libx264", "-preset", "fast", "-crf", "18",
            norm_clip_path,
        ],
        check=True,
    )
    return norm_clip_path


def assemble_video(clip_paths, audio_path, subs_path, output_path, format_type):
    """Stitches clips, adds watermark, burns captions, and mixes copyright-free BGM."""
    with open("temp/clips.txt", "w", encoding="utf-8") as f:
        for clip in clip_paths:
            f.write(f"file '{os.path.abspath(clip)}'\n")

    subprocess.run(
        [
            "ffmpeg", "-y", "-f", "concat", "-safe", "0",
            "-i", "temp/clips.txt", "-c", "copy", "temp/merged_video.mp4",
        ],
        check=True,
    )

    # Adjust caption size and watermark placement for Short (9:16) vs Long (16:9)
    if format_type == "long":
        subtitle_style = (
            "FontName=Arial,FontSize=15,Bold=1,PrimaryColour=&H0000D7FF,"
            "OutlineColour=&H00000000,BorderStyle=1,Outline=2,Shadow=1,Alignment=2,MarginV=35"
        )
        watermark_filter = (
            f"drawtext=text='{CHANNEL_HANDLE}':fontcolor=white@0.55:fontsize=20:"
            f"x=w-text_w-30:y=30:shadowcolor=black@0.6:shadowx=2:shadowy=2"
        )
    else:
        subtitle_style = (
            "FontName=Arial,FontSize=19,Bold=1,PrimaryColour=&H0000D7FF,"
            "OutlineColour=&H00000000,BorderStyle=1,Outline=2,Shadow=1,Alignment=2,MarginV=65"
        )
        watermark_filter = (
            f"drawtext=text='{CHANNEL_HANDLE}':fontcolor=white@0.55:fontsize=22:"
            f"x=(w-text_w)/2:y=55:shadowcolor=black@0.6:shadowx=2:shadowy=2"
        )

    video_filters = (
        f"eq=saturation=1.15:contrast=1.05,"
        f"{watermark_filter},"
        f"subtitles={subs_path}:force_style='{subtitle_style}'"
    )

    bg_music = "assets/bg_music.mp3"
    if os.path.exists(bg_music):
        cmd = [
            "ffmpeg", "-y",
            "-i", "temp/merged_video.mp4",
            "-i", audio_path,
            "-stream_loop", "-1", "-i", bg_music,
            "-vf", video_filters,
            "-filter_complex", "[1:a]volume=1.0[vo];[2:a]volume=0.12[bgm];[vo][bgm]amix=inputs=2:duration=first[aout]",
            "-map", "0:v", "-map", "[aout]",
            "-c:v", "libx264", "-crf", "18", "-preset", "fast",
            "-c:a", "aac", "-b:a", "192k",
            "-shortest", output_path,
        ]
    else:
        print("Warning: assets/bg_music.mp3 not found. Rendering with voiceover only.")
        cmd = [
            "ffmpeg", "-y",
            "-i", "temp/merged_video.mp4",
            "-i", audio_path,
            "-vf", video_filters,
            "-c:v", "libx264", "-crf", "18", "-preset", "fast",
            "-c:a", "aac", "-b:a", "192k",
            "-shortest", output_path,
        ]

    subprocess.run(cmd, check=True)


def send_to_telegram(video_path, package, format_type):
    """Sends the finished MP4 plus copy-pasteable viral Title, Description, and Hashtags."""
    bot_token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    if not bot_token or not chat_id:
        print("Telegram credentials missing. Skipping upload.")
        return

    badge = (
        "📱 DAILY VERTICAL SHORT (9:16)"
        if format_type == "short"
        else "🖥️ DAILY LONG VIDEO (16:9)"
    )
    title = html.escape(package["title"])
    description = html.escape(package["description"])
    hashtags = html.escape(package["hashtags"])

    caption_text = (
        f"<b>{badge}</b>\n\n"
        f"📌 <b>Title:</b>\n<code>{title}</code>\n\n"
        f"📝 <b>Description:</b>\n{description}\n\n"
        f"🏷️ <b>Hashtags:</b>\n{hashtags}"
    )

    url = f"https://api.telegram.org/bot{bot_token}/sendVideo"
    with open(video_path, "rb") as video:
        response = requests.post(
            url,
            data={
                "chat_id": chat_id,
                "caption": caption_text[:1024],
                "parse_mode": "HTML",
            },
            files={"video": video},
        )
    print("Telegram upload status:", response.status_code, response.text)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--topic", default="")
    parser.add_argument("--format", choices=["short", "long"], default="short")
    parser.add_argument("--model", default="wan-2.1-i2v")
    args = parser.parse_args()

    # Clean temp folder before starting so Short/Long clips never collide
    if os.path.exists("temp"):
        shutil.rmtree("temp")
    os.makedirs("temp", exist_ok=True)
    os.makedirs("output", exist_ok=True)

    past_topics = load_history()
    aspect_ratio = "9:16" if args.format == "short" else "16:9"
    topic = (
        args.topic.strip()
        if args.topic.strip()
        else pick_daily_topic(args.format, past_topics)
    )
    print(f"Selected Topic ({args.format}): {topic}")

    package = generate_food_origin_package(topic, args.format)

    audio_path = "temp/voiceover.mp3"
    subs_path = "temp/captions.srt"
    asyncio.run(generate_voiceover(package["narration"], audio_path, subs_path))

    clip_paths = []
    scenes = package["scenes"]
    for i, scene_prompt in enumerate(scenes):
        clip = generate_ai_clip(scene_prompt, aspect_ratio, args.model, i, len(scenes))
        clip_paths.append(clip)

    final_video = f"output/final_{args.format}.mp4"
    assemble_video(clip_paths, audio_path, subs_path, final_video, args.format)
    send_to_telegram(final_video, package, args.format)

    # Save topic to history.txt so it is never repeated
    save_to_history(topic)
    print(f"Successfully finished {args.format} video for: {topic}")


if __name__ == "__main__":
    main()
